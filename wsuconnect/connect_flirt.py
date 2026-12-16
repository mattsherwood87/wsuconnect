#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Copywrite Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 21 Jan 2021
#
# Modified on 16 Dec 2026 - rewritten for fMRIPrep/sMRIPrep/ASLPrep anatomical outputs (support_tools/flirt.py v4),
#                           --type replaces --asl/--T1/--apt, one condor .output/.error/.log per image, --qc-summary
# Modified on 5 Aug 2024 - modified database query - input bids labels are now split and utilized as inidividual inclusion items
# Modified on 23 May 2023 - updated to WSU implementation
# Modified on 9 Nov 2021 - added logs support in struc_flirt and asl_2d_flirt
# Modified on 21 Jan 2021

import os
import argparse
import datetime
import re
from pycondor import Dagman

import wsuconnect.support_tools as st
from wsuconnect.support_tools.flirt import flirt as run_flirt, load_control_file, find_inputs, qc_summary


# GLOBAL INFO
#versioning
VERSION = '3.0.0'
DATE = '16 December 2026'


# ******************* PARSE COMMAND LINE ARGUMENTS ********************
#input argument parser
parser = argparse.ArgumentParser(description="Register images (e.g., APTw, ASL) to the T1w with FSL FLIRT (using fMRIPrep/sMRIPrep/ASLPrep anatomy, or its own BET and FLIRT to FSL MNI when the control file sets anatomy_source to fsl), apply the registration to secondary images (e.g., MTRasym), carry everything to T1w, FreeSurfer T1 and standard space, and write QC figures and HTML reports, as defined in the project's <image_type>_flirt_input.json.")
parser.add_argument('-p','--project', required=True, action="store", dest="PROJECT", help="Perform FLIRT for the selected project (project identifier in credentials.json)", default=None)
parser.add_argument('-t','--type', required=True, nargs='+', action="store", dest="TYPES", help="image type(s) to register, e.g. apt or asl; each reads <project>_<type>_flirt_input.json from the project's code directory")
parser.add_argument('--subjects', nargs='+', action="store", dest="SUBJECTS", help="only process these subjects (default: all subjects in participants.tsv that are not discarded)", default=None)
parser.add_argument('--qc-summary', action="store_true", dest="QC_SUMMARY", help="do not register; collect the QC metrics of finished registrations into derivatives/flirt-<type>_qc.tsv and .html", default=False)
parser.add_argument('--overwrite', action="store_true", dest="OVERWRITE", help="Redo registrations that already have a report", default=False)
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
        print(f"connect_flirt.py version {VERSION} dated {DATE}")
    st.creds.read(options.PROJECT)

    dagman = None
    nJobs = 0
    for imageType in options.TYPES:
        controlFile = os.path.join(st.creds.dataDir, 'code', f"{options.PROJECT}_{imageType}_flirt_input.json")
        if not os.path.isfile(controlFile):
            print(f"ERROR: control file not found, skipping {imageType}: {controlFile}")
            continue
        params = load_control_file(controlFile)

        if options.QC_SUMMARY:
            qc_summary(st.creds.dataDir, params['main_image_params']['output_bids_location'])
            continue

        filesToProcess = find_inputs(st.creds.dataDir, params, options.SUBJECTS)
        if options.progress:
            print(f"Found {len(filesToProcess)} {imageType} images")

        job = None
        for f in filesToProcess:
            st.subject.get_id(f)
            st.subject.check(st.creds.dataDir)
            if st.subject.discard:
                print(f"Did not add {f} - subject discarded")
                continue

            if not options.SUBMIT:
                try:
                    run_flirt(f, st.creds.dataDir, controlFile, overwrite=options.OVERWRITE, progress=options.progress)
                except Exception as e:
                    print(f"ERROR: {imageType} registration failed for {f}: {e}")
                continue

            if not dagman:
                now = datetime.datetime.today().strftime('%Y%m%d_%H%M')
                base = os.path.join(st.creds.dataDir, 'code', 'processing_logs', 'connect_flirt')
                os.makedirs(base, exist_ok=True)
                submit = os.path.join(base, f"flirt_{now}.submit")
                error = os.path.join(base, f"flirt_{now}.error")
                output = os.path.join(base, f"flirt_{now}.output")
                log = os.path.join(base, f"flirt_{now}.log")
                dagman = Dagman(name=f"{options.PROJECT}-flirt", submit=submit)
            if not job:
                job = st.condor.create_python_condor_job(f"{imageType}_flirt",
                                                         'flirt.py',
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
                                                         #run flirt.py where it is (on the /resshare mount) instead of
                                                         #a copy in HTCondor's /var/lib/condor/execute scratch
                                                         extra_lines=['transfer_executable = False'])

            argStr = f"--in-file {f} --data-dir {st.creds.dataDir} --control-file {controlFile}"
            if options.OVERWRITE:
                argStr += ' --overwrite'
            if options.progress:
                argStr += ' --progress'
            #name each argument so condor writes a separate .output/.error/.log per image
            jobName = re.sub(r'[^A-Za-z0-9_-]', '_', os.path.basename(f).split('.')[0])
            job.add_arg(argStr, name=jobName)
            nJobs += 1
            if options.progress:
                print(f"Added {imageType} registration job for {f}")

    if dagman and nJobs:
        dagman.build_submit()
        print(f"Submitted {nJobs} registration jobs. When they finish, run connect_flirt.py -p {options.PROJECT} -t {' '.join(options.TYPES)} --qc-summary")
