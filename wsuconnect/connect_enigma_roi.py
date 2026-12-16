#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Created by Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 16 Dec 2026
#
# Modified on 16 Dec 2026 - transfer_executable = False (run the script from the bind-mounted package, not a
#                           copy in /var/lib/condor/execute); jobs get the full --enigma-dir path

import os
import argparse
import datetime
import re
from pycondor import Dagman

import wsuconnect.support_tools as st
from wsuconnect.support_tools.enigma_roi import enigma_roi, organize_enigma, find_enigma_files, default_enigma_dir, DTI_METRICS
from wsuconnect.support_tools.flirt import find_inputs, parse_bids


# GLOBAL INFO
#versioning
VERSION = '1.0.1'
DATE = '16 December 2026'

# ******************* PARSE COMMAND LINE ARGUMENTS ********************

#input argument parser
parser = argparse.ArgumentParser(description="Run the ENIGMA-DTI protocol on the dtifit outputs of connect_dti_preprocess.py: register each FA to the ENIGMA-DTI FA template (FLIRT + FNIRT), project FA, MD, AD and RD onto the ENIGMA skeleton, and write the mean of each map in each JHU white matter region (derivatives/sub-<label>/ses-<label>/dwi/*_space-ENIGMA_desc-JHU_roistats.tsv). With --organize, also combine every session into derivatives/group_dwi/enigma_<metric>.csv. The ENIGMA-DTI template, masks, skeleton, JHU atlas and look-up table are read from the package's data/enigma folder.")
parser.add_argument('-p','--project', required=True, action="store", dest="PROJECT", help="Run the ENIGMA-DTI ROI protocol for the selected project (project identifier in credentials.json)", default=None)
parser.add_argument('--subjects', action='store', dest='SUBJECTS', default=None, nargs='+', help='only process these subjects (default: all subjects in participants.tsv that are not discarded)')
parser.add_argument('--metrics', action='store', dest='METRICS', nargs='+', default=None, help=f"DTI maps to measure (default: {' '.join(DTI_METRICS)})")
parser.add_argument('--enigma-dir', action='store', dest='ENIGMA_DIR', default=None, help="folder with the ENIGMA-DTI files (default: the package's data/enigma)")
parser.add_argument('--organize', action="store_true", dest="ORGANIZE", help="after the sessions finish, combine every session table into derivatives/group_dwi (enigma_long.csv and enigma_<metric>.csv)", default=False)
parser.add_argument('--organize-only', action="store_true", dest="ORGANIZE_ONLY", help="do not process sessions; only rebuild the group tables in derivatives/group_dwi", default=False)
parser.add_argument('--split-by', action='store', dest='SPLITBY', default=None, help="participants.tsv column (e.g. group); also write one group table per value of this column")
parser.add_argument('--keep-work', action="store_true", dest="KEEP_WORK", help="keep the intermediate images of each session", default=False)
parser.add_argument('--overwrite', action="store_true", dest="OVERWRITE", help="Redo sessions that already have an ROI table", default=False)
parser.add_argument('-s', '--submit', action="store_true", dest="SUBMIT", help="Submit jobs to HTCondor for parallel processing (in the wsuconnect/neuro Docker container)", default=False)
parser.add_argument('-v', '--version', action="store_true", dest="version", help="Display the current version")
parser.add_argument('--progress', action="store_true", dest="progress", help="Show progress (default FALSE)", default=False)


# ******************* MAIN ********************
if __name__ == '__main__':
    """
    The entry point of this program.
    """
    options = parser.parse_args()
    if options.version:
        print(f"connect_enigma_roi.py version {VERSION} dated {DATE}")
    st.creds.read(options.PROJECT)

    participantsFile = os.path.join(st.creds.dataDir, 'rawdata', 'participants.tsv')
    if not os.path.isfile(participantsFile):
        participantsFile = None

    if options.ORGANIZE_ONLY:
        organize_enigma(st.creds.dataDir, participants_tsv=participantsFile, split_by=options.SPLITBY)
        raise SystemExit

    #fail early (before submitting) if data/enigma is incomplete; the jobs get the full path
    enigmaDir = os.path.abspath(options.ENIGMA_DIR) if options.ENIGMA_DIR else default_enigma_dir()
    find_enigma_files(enigmaDir)

    #dtifit FA maps in derivatives/sub-*/[ses-*/]dwi (not the space-<label> outputs of dti_flirt or this program)
    params = {'main_image_params': {'input_bids_location': 'derivatives',
                                    'input_bids_labels': {'suffix': 'FA', 'extension': 'nii.gz'}}}
    filesToProcess = [f for f in find_inputs(st.creds.dataDir, params, options.SUBJECTS)
                      if os.path.basename(os.path.dirname(f)) == 'dwi' and 'description' not in parse_bids(f)]
    if options.progress:
        print(f"Found {len(filesToProcess)} dtifit FA images")

    dagman = None
    job = None
    nJobs = 0
    for f in filesToProcess:
        st.subject.get_id(f)
        st.subject.check(st.creds.dataDir)
        if st.subject.discard:
            print(f"Did not add {f} - subject discarded")
            continue

        if not options.SUBMIT:
            try:
                enigma_roi(f, st.creds.dataDir, enigma_dir=enigmaDir, metrics=options.METRICS,
                           keep_work=options.KEEP_WORK, overwrite=options.OVERWRITE, progress=options.progress)
            except Exception as e:
                print(f"ERROR: ENIGMA ROI protocol failed for {f}: {e}")
            continue

        if not dagman:
            now = datetime.datetime.today().strftime('%Y%m%d_%H%M')
            base = os.path.join(st.creds.dataDir, 'code', 'processing_logs', 'connect_enigma_roi')
            os.makedirs(base, exist_ok=True)
            submit = os.path.join(base, f"enigma_roi_{now}.submit")
            error = os.path.join(base, f"enigma_roi_{now}.error")
            output = os.path.join(base, f"enigma_roi_{now}.output")
            log = os.path.join(base, f"enigma_roi_{now}.log")
            dagman = Dagman(name=f"{options.PROJECT}-enigma_roi", submit=submit)
            job = st.condor.create_python_condor_job('enigma_roi',
                                                     'enigma_roi.py',
                                                     st.creds.machineNames,
                                                     submit,
                                                     error,
                                                     output,
                                                     log,
                                                     dagman,
                                                     docker=True,
                                                     docker_image='wsuconnect/neuro:docker',
                                                     docker_mount_if=st.creds.dockerMountIf,
                                                     request_cpus=1,
                                                     request_memory='8g',
                                                     extra_lines=['transfer_executable = False'])

        argStr = f"--in-file {f} --data-dir {st.creds.dataDir}"
        argStr += f" --enigma-dir {enigmaDir}"
        if options.METRICS:
            argStr += ' --metrics ' + ' '.join(options.METRICS)
        if options.KEEP_WORK:
            argStr += ' --keep-work'
        if options.OVERWRITE:
            argStr += ' --overwrite'
        if options.progress:
            argStr += ' --progress'
        #name each argument so condor writes a separate .output/.error/.log per session
        jobName = re.sub(r'[^A-Za-z0-9_-]', '_', os.path.basename(f).split('.')[0])
        job.add_arg(argStr, name=jobName)
        nJobs += 1
        if options.progress:
            print(f"Added ENIGMA ROI job for {f}")

    if options.ORGANIZE:
        if options.SUBMIT and nJobs:
            #runs after every session job has finished
            job_organize = st.condor.create_python_condor_job('organize_enigma',
                                                              'enigma_roi.py',
                                                              st.creds.machineNames,
                                                              submit,
                                                              error,
                                                              output,
                                                              log,
                                                              dagman,
                                                              docker=True,
                                                              docker_image='wsuconnect/neuro:docker',
                                                              docker_mount_if=st.creds.dockerMountIf,
                                                              request_cpus=1,
                                                              request_memory='2g',
                                                              extra_lines=['transfer_executable = False'])
            argStr = f"--organize --data-dir {st.creds.dataDir}"
            if participantsFile:
                argStr += f" --participants {participantsFile}"
            if options.SPLITBY:
                argStr += f" --split-by {options.SPLITBY}"
            job_organize.add_arg(argStr, name='organize_enigma')
            job.add_child(job_organize)
        elif not options.SUBMIT:
            organize_enigma(st.creds.dataDir, participants_tsv=participantsFile, split_by=options.SPLITBY)

    if dagman and nJobs:
        dagman.build_submit()
        print(f"Submitted {nJobs} ENIGMA ROI jobs" + (" and the group table job" if options.ORGANIZE else
              f". When they finish, run connect_enigma_roi.py -p {options.PROJECT} --organize-only"))
