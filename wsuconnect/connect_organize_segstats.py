#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Created by Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 28 Dec 2020
#
# Modified on 17 April 2023 - update to WSU implementatttion
# Modified on 16 Dec 2026 - rewritten as a general organizer for connect_compute_segstats.py output
#                           (the earlier ENIGMA cortical-measures version is in git history, commit 40ea607)

import os
import argparse
import sys
import json

import wsuconnect.support_tools as st
from wsuconnect.support_tools.organize_segstats import segstats_dat_globs, organize_options


# GLOBAL INFO
#versioning
VERSION = '3.0.0'
DATE = '16 December 2026'


# ******************* PARSE COMMAND LINE ARGUMENTS ********************
#input argument parser
parser = argparse.ArgumentParser(description="Combine the segmentation statistics from connect_compute_segstats.py (every participant and session) into group tables in derivatives/group_<type> (e.g. group_dwi), one table per metric, as defined in the project's compute_segstats_input.json.")
parser.add_argument('-p','--project', required=True, action="store", dest="PROJECT", help="select a project (project identifier in credentials.json)", default=None)
parser.add_argument('--cbf', action="store_true", dest="cbf", help="Organize segstats for CBF")
parser.add_argument('--apt', action="store_true", dest="apt", help="Organize segstats for APT")
parser.add_argument('--dti', action="store_true", dest="dti", help="Organize segstats for DTI")
parser.add_argument('--func', action="store_true", dest="func", help="Organize segstats for fMRI")
parser.add_argument('--t1w', action="store_true", dest="T1w", help="Organize segstats for T1W")
parser.add_argument('--stat', action='append', dest="STAT", help="mri_segstats column(s) for the wide tables, e.g. --stat Mean --stat StdDev (overrides the input JSON; default Mean)", default=None)
parser.add_argument('--include', action='store', dest="INCLUDE", help="only keep regions whose name matches this regular expression, e.g. 'ctx' (overrides the input JSON)", default=None)
parser.add_argument('--exclude', action='store', dest="EXCLUDE", help="drop regions whose name matches this regular expression (overrides the input JSON)", default=None)
parser.add_argument('--split-by', action='store', dest="SPLITBY", help="participants.tsv column, e.g. group; also write one table per value (overrides the input JSON)", default=None)
parser.add_argument('-v', '--version', action="store_true", dest="version", help="Display the current version")


# ******************* MAIN ********************
if __name__ == '__main__':
    """
    The entry point of this program.
    """
    options = parser.parse_args()
    if options.version:
        print('connect_organize_segstats.py version {0}.'.format(VERSION)+" DATED: "+DATE)
        sys.exit()

    st.creds.read(options.PROJECT)

    segstatsInputFile = os.path.join(st.creds.dataDir,'code',options.PROJECT + '_compute_segstats_input.json')
    if not os.path.isfile(segstatsInputFile):
        print(f"ERROR: {segstatsInputFile} not found")
        sys.exit(1)
    with open(segstatsInputFile) as j:
        segstatsInput = json.load(j)

    groupIdFile = os.path.join(st.creds.dataDir,'rawdata','participants.tsv')
    if not os.path.isfile(groupIdFile):
        print(f"WARNING: {groupIdFile} not found, tables will have no participant information")
        groupIdFile = None

    ls_inputType = [k for k in ['cbf','apt','dti','func','T1w'] if getattr(options,k) and k in segstatsInput.keys()]
    if not ls_inputType:
        parser.print_help()
        sys.exit()

    for inputType in ls_inputType:
        entry = segstatsInput[inputType]
        kwargs = organize_options(entry)
        if options.STAT:
            kwargs['stats'] = options.STAT
        for k, v in (('include',options.INCLUDE),('exclude',options.EXCLUDE),('split_by',options.SPLITBY)):
            if v:
                kwargs[k] = v

        outDir = os.path.join(st.creds.dataDir,'derivatives','group_' + entry['type'])
        print(f"\n{inputType}: writing tables to {outDir}")
        st.organize_segstats(segstats_dat_globs(st.creds.dataDir,entry),outDir,prefix=inputType,participants_tsv=groupIdFile,**kwargs)
