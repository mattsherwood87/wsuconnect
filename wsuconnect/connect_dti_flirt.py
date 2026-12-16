#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Created by Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 21 Jan 2021
#
# Modified on 16 December 2026 - rewritten for support_tools/dti_flirt.py v3 (T1w, FreeSurfer T1 and MNI outputs
#                                for every scalar DTI map, AD/RD, QC reports), one condor .output/.error/.log per
#                                session, --qc-summary
# Modified on 2 September 2025 - revised for docker implementation
# Modified on 23 May 2023 - updated to WSU implementation
# Modified on 9 Nov 2021 - added logs support in struc_flirt and asl_2d_flirt
# Modified on 21 Jan 2021

import os
import argparse
import datetime
import re
from pycondor import Dagman

import wsuconnect.support_tools as st
from wsuconnect.support_tools.dti_flirt import dti_flirt, load_dti_control_file, find_dti_inputs
from wsuconnect.support_tools.flirt import qc_summary


# GLOBAL INFO
#versioning
VERSION = '3.0.0'
DATE = '16 December 2026'

# ******************* PARSE COMMAND LINE ARGUMENTS ********************

#input argument parser
parser = argparse.ArgumentParser(description="Register preprocessed DTI (connect_dti_preprocess.py outputs) to the fMRIPrep/sMRIPrep T1w with FSL FLIRT, add axial (AD) and radial (RD) diffusivity maps, carry FA, MD, AD, RD, L1-L3, MO, S0 and the brain mask to T1w, FreeSurfer T1 (space-FST1w) and standard space, and write QC figures and HTML reports. Settings come from the project's dti_flirt_input.json if it exists.")
parser.add_argument('-p','--project', required=True,action="store", dest="PROJECT", help="Perform FLIRT for the selected project (project identifier in credentials.json)", default=None)
parser.add_argument('--subjects', action='store', dest='SUBJECTS', default=None, nargs='+', help='only process these subjects (default: all subjects in participants.tsv that are not discarded)')
parser.add_argument('--qc-summary', action="store_true", dest="QC_SUMMARY", help="do not register; collect the QC metrics of finished registrations into derivatives/flirt-dwi_qc.tsv and .html", default=False)
parser.add_argument('--overwrite', action="store_true", dest="OVERWRITE", help="Redo sessions that already have a report", default=False)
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
        print(f"connect_dti_flirt.py version {VERSION} dated {DATE}")
    st.creds.read(options.PROJECT)

    controlFile = os.path.join(st.creds.dataDir, 'code', f"{options.PROJECT}_dti_flirt_input.json")
    if not os.path.isfile(controlFile):
        print(f"No {os.path.basename(controlFile)} in the project's code directory, using the DTI defaults")
        controlFile = None
    params = load_dti_control_file(controlFile)

    if options.QC_SUMMARY:
        qc_summary(st.creds.dataDir, params['main_image_params']['output_bids_location'])
        raise SystemExit

    filesToProcess = find_dti_inputs(st.creds.dataDir, params, options.SUBJECTS)
    if options.progress:
        print(f"Found {len(filesToProcess)} dtifit S0 images")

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
                dti_flirt(f, st.creds.dataDir, controlFile, overwrite=options.OVERWRITE, progress=options.progress)
            except Exception as e:
                print(f"ERROR: DTI registration failed for {f}: {e}")
            continue

        if not dagman:
            now = datetime.datetime.today().strftime('%Y%m%d_%H%M')
            base = os.path.join(st.creds.dataDir, 'code', 'processing_logs', 'connect_dti_flirt')
            os.makedirs(base, exist_ok=True)
            submit = os.path.join(base, f"dti_flirt_{now}.submit")
            error = os.path.join(base, f"dti_flirt_{now}.error")
            output = os.path.join(base, f"dti_flirt_{now}.output")
            log = os.path.join(base, f"dti_flirt_{now}.log")
            dagman = Dagman(name=f"{options.PROJECT}-dti_flirt", submit=submit)
            job = st.condor.create_python_condor_job('dti_flirt',
                                                     'dti_flirt.py',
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
                                                     request_memory='8g')

        argStr = f"--in-file {f} --data-dir {st.creds.dataDir}"
        if controlFile:
            argStr += f" --control-file {controlFile}"
        if options.OVERWRITE:
            argStr += ' --overwrite'
        if options.progress:
            argStr += ' --progress'
        #name each argument so condor writes a separate .output/.error/.log per session
        jobName = re.sub(r'[^A-Za-z0-9_-]', '_', os.path.basename(f).split('.')[0])
        job.add_arg(argStr, name=jobName)
        nJobs += 1
        if options.progress:
            print(f"Added DTI registration job for {f}")

    if dagman and nJobs:
        dagman.build_submit()
        print(f"Submitted {nJobs} DTI registration jobs. When they finish, run connect_dti_flirt.py -p {options.PROJECT} --qc-summary")
