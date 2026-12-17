#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Copywrite Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 27 July 2023
#
# Modified on 7 Feb 2024 - added condor job support
# Modified on 16 Dec 2026 - several metrics per input type ("metrics" in the input JSON) and --organize
#                         - "mul" in the input JSON keeps the precision of small values (MD/AD/RD)
#                         - "seg" in the input JSON selects the FreeSurfer segmentation(s) (aparc+aseg default, wmparc,
#                           or a list such as ["aparc+aseg","wmparc"] for gray and white matter in one run)

import os
# import pymysql
import argparse
import sys
import pandas as pd
import numpy as np
from glob import glob as glob
import datetime
from pycondor import Dagman
import json
import re


#local import
# REALPATH = os.path.dirname(os.path.realpath(__file__))
# sys.path.append(REALPATH)

import wsuconnect.support_tools as st
from wsuconnect.support_tools.organize_segstats import segstats_patterns, segstats_dat_globs, organize_options, segstats_multiplier, segstats_segs



# GLOBAL INFO
#versioning
VERSION = '3.3.0'
DATE = '16 December 2026'


# ******************* PARSE COMMAND LINE ARGUMENTS ********************
#input argument parser
parser = argparse.ArgumentParser(description="Compute segmentation statistics (CBF, APT, DTI, fMRI or T1w) within FreeSurfer aparc+aseg (or wmparc white-matter) regions, as defined in the project's compute_segstats_input.json.")

parser.add_argument('-p','--project', required=True, action="store", dest="PROJECT", help="select a project (project identifier in credentials.json)", default=None)
parser.add_argument('--cbf', action="store_true", dest="cbf", help="Compute segstats for CBF")
parser.add_argument('--apt', action="store_true", dest="apt", help="Compute segstats for APT")
parser.add_argument('--dti', action="store_true", dest="dti", help="Compute segstats for DTI")
parser.add_argument('--func', action="store_true", dest="func", help="Compute segstats for fMRI")
parser.add_argument('--t1w', action="store_true", dest="T1w", help="Compute segstats for T1W")
parser.add_argument('-s', '--submit', action="store_true", dest="SUBMIT", help="Submit jobs to HTCondor for parallel processing", default=False)
parser.add_argument('-v', '--version', action="store_true", dest="version", help="Display the current version")
parser.add_argument('--overwrite', action="store_true", dest="OVERWRITE", help="Force segstats computation", default=False)
parser.add_argument('--organize', action="store_true", dest="ORGANIZE", help="After segstats, combine the .dat files into group tables in derivatives/group_<type> (e.g. group_dwi) (see connect_organize_segstats.py); with --submit this runs as a final HTCondor job", default=False)
parser.add_argument('--progress', action="store_true", dest="progress", help="Show progress (default FALSE)", default=False)


# ******************* EVALUATE COMMAND LINE ARGUMENTS ********************
def evaluate_args(options):
    
    #SEARCHTABLE=None
    groupIdFile = None    

    if os.path.isfile(os.path.join(st.creds.dataDir,'rawdata','participants.tsv')):
        groupIdFile = os.path.join(st.creds.dataDir,'rawdata','participants.tsv')

    segstatsInputFile = os.path.join(st.creds.dataDir,'code',options.PROJECT + '_compute_segstats_input.json')
    if not os.path.isfile(segstatsInputFile):
        print(f"ERROR: {segstatsInputFile} not found")
        sys.exit(1)

    with open(segstatsInputFile) as j:
        segstatsInput = json.load(j)


    return groupIdFile, segstatsInput



# ******************* MAIN ********************
if __name__ == '__main__':
    """
    The entry point of this program.
    """
    #read crendentials from $SCRATCH_DIR/instance_ids.json

    #get and evaluate options
    options = parser.parse_args()
    st.creds.read(options.PROJECT)
    groupIdFile, segstatsInput = evaluate_args(options)

    ls_inputType = []
    for k, v in vars(options).items():
        if k in ['cbf','apt','dti','func','T1w'] and k in segstatsInput.keys() and v:
            ls_inputType.append(k)
    if not ls_inputType:
        parser.print_help()
        sys.exit()


    #do some prep for parallel processing 
    if options.SUBMIT:
        #get some precursors
        now = datetime.datetime.today().strftime('%Y%m%d_%H%M')
        base = os.path.join(st.creds.dataDir,'code','processing_logs','connect_segstats')
        if not os.path.isdir(base):
            os.makedirs(base)

        #output files
        submit = os.path.join(base,'segstats_' + now + '.submit')
        error = os.path.join(base,'segstats_' + now + '.error')
        output = os.path.join(base,'segstats_' + now + '.output')
        log = os.path.join(base,'segstats_' + now + '.log')
        dagman = Dagman(name=options.PROJECT + '-segstats', submit=submit)

        job_segstats = st.condor.create_python_condor_job('compute_segstats',
                                                              'compute_segstats.py',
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
                                                              request_memory='2g')
        segstats_flag = False

    try:
        #read participants tsv file
        df_participants = pd.read_csv(groupIdFile, sep='\t')
   
    except FileNotFoundError as e:
        print("Error Message: {0}".format(e))
        sys.exit()

    #sort participants
    df_participants.sort_values(by=['participant_id'])

    #skip those with 'discard' set to true
    if 'discard' in df_participants.columns:
        df_participants = df_participants[~df_participants['discard']]

    #find every segmentation used by the selected input types ("seg" in the input JSON,
    #default aparc+aseg) and group them by segmentation, subject and session
    d_segsByName = {}
    for segName in sorted(set(s for t in ls_inputType for s in segstats_segs(segstatsInput[t]))):
        segRegex = '^' + segName.replace('.','[.]').replace('+','[+]') + '[.]mgz$'
        allSegsToProcess = st.mysql.sql_query(searchtable=st.creds.searchTable,regex=segRegex,searchcol='filename',progress=False)
        d_segsByName[segName] = {}
        for asegToProcess in sorted(allSegsToProcess):
            if 'fsaverage' in asegToProcess or os.path.basename(asegToProcess) != segName + '.mgz':
                continue
            st.subject.get_id(asegToProcess)
            d_segsByName[segName].setdefault(st.subject.id, {}).setdefault(st.subject.sesNum, []).append(asegToProcess)
        print(f"found {sum(len(v) for d in d_segsByName[segName].values() for v in d.values())} {segName}.mgz segmentations")
    subIds = sorted(set(s for d in d_segsByName.values() for s in d))

    #expand each input type into one search pattern per metric
    segstatsPatterns = {inputType: segstats_patterns(segstatsInput[inputType]) for inputType in ls_inputType}

    segstats_flag = False
    for subId in subIds:

        #loop over all provided imaging types
        for inputType in ls_inputType:
            ls_segNames = [n for n in segstats_segs(segstatsInput[inputType]) if d_segsByName[n].get(subId)]
            if not ls_segNames:
                continue

            #find the input files for every session of this subject (one search per metric, e.g. FA, MD, AD, RD)
            inTargFiles = []
            d_fileMul = {}
            for metric, regex in segstatsPatterns[inputType]:
                searchPath = os.path.join(st.creds.dataDir,'derivatives','sub-' + subId,'ses-*',*regex)
                print(searchPath)
                found = [f for f in glob(searchPath) if 'space-FS' not in os.path.basename(f)]
                inTargFiles.extend(found)
                #optional multiplier ("mul") so mri_segstats keeps the precision of small values (MD/AD/RD)
                d_fileMul.update({f: segstats_multiplier(segstatsInput[inputType],metric) for f in found})
            inTargFiles = sorted(set(inTargFiles))
            print(len(inTargFiles))

            for inTargFile in inTargFiles:
                st.subject.get_id(inTargFile)
                st.subject.check(st.creds.dataDir)
                print(f"\tsub-{st.subject.id}, ses-{st.subject.sesNum}, discard: {st.subject.discard}")
                if st.subject.discard:
                    continue

                outDir = os.path.join(st.creds.dataDir,'derivatives','sub-' + st.subject.id, 'ses-' + st.subject.sesNum,segstatsInput[inputType]['type'])

                #one segstats run per segmentation (e.g. aparc+aseg for cortex, wmparc for white matter)
                for segName in ls_segNames:
                    d_subSegs = d_segsByName[segName][subId]
                    ls_subSegs = [s for segs in d_subSegs.values() for s in segs]

                    #pair the input file with the segmentation from the same session,
                    #or with the subject's only segmentation when FreeSurfer was not run sessionwise
                    if st.subject.sesNum in d_subSegs and len(d_subSegs[st.subject.sesNum]) == 1:
                        asegToProcess = d_subSegs[st.subject.sesNum][0]
                    elif len(ls_subSegs) == 1:
                        asegToProcess = ls_subSegs[0]
                    else:
                        print(f"\tWARNING: no unique {segName}.mgz for sub-{st.subject.id} ses-{st.subject.sesNum}, skipping {inTargFile}")
                        for s in ls_subSegs:
                            print(f"\t\tfound: {s}")
                        continue
                    print(f"\tusing segmentation: {asegToProcess}")

                    if options.SUBMIT:
                        argStr = f'--in-file {inTargFile} --seg {asegToProcess} --out-dir {outDir}'
                        if d_fileMul.get(inTargFile):
                            argStr += f' --mul {d_fileMul[inTargFile]:g}'
                        if options.OVERWRITE:
                            argStr += ' --overwrite'
                        #name each argument so condor writes a separate .output/.error/.log per input file
                        jobName = re.sub(r'[^A-Za-z0-9_-]','_',os.path.basename(inTargFile).replace('.nii.gz','') + '_' + segName)
                        job_segstats.add_arg(argStr, name=jobName)
                        segstats_flag = True
                        if options.progress:
                            print('Added job for mri_segstats for ' + inTargFile)
                    else:
                        st.compute_segstats(inTargFile,asegToProcess,outDir,options.OVERWRITE,d_fileMul.get(inTargFile))

    #combine the .dat files into group tables
    if options.ORGANIZE:
        for inputType in ls_inputType:
            entry = segstatsInput[inputType]
            datGlobs = segstats_dat_globs(st.creds.dataDir,entry)
            outDir = os.path.join(st.creds.dataDir,'derivatives','group_' + entry['type'])
            kwargs = organize_options(entry)
            if options.SUBMIT:
                if not segstats_flag:
                    continue
                #runs after every segstats job has finished
                job_organize = st.condor.create_python_condor_job('organize_segstats_' + inputType,
                                                                  'organize_segstats.py',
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
                                                                  request_memory='2g')
                argStr = ' '.join(f'--dat-glob {g}' for g in datGlobs) + f' --out-dir {outDir} --prefix {inputType}'
                if groupIdFile:
                    argStr += f' --participants {groupIdFile}'
                for stat in kwargs['stats']:
                    argStr += f' --stat {stat}'
                for opt in ('include','exclude'):
                    if isinstance(kwargs[opt],dict):
                        for seg, regex in kwargs[opt].items():
                            if regex:
                                argStr += f" --{opt}-for {seg} {regex}"
                    elif kwargs[opt]:
                        argStr += f" --{opt} {kwargs[opt]}"
                if kwargs['split_by']:
                    argStr += f" --split-by {kwargs['split_by']}"
                job_organize.add_arg(argStr, name='organize_' + inputType)
                job_segstats.add_child(job_organize)
            else:
                st.organize_segstats(datGlobs,outDir,prefix=inputType,participants_tsv=groupIdFile,**kwargs)

    if segstats_flag:
        dagman.build_submit()
    
