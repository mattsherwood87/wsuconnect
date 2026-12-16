#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Copywrite: Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 26 July 2023
#
# Modified on 16 Dec 2026 - rewritten on top of support_tools/flirt.py v4: the dtifit S0 is registered to the
#                           fMRIPrep/sMRIPrep preprocessed T1w with FLIRT and every scalar DTI map (FA, MD, AD,
#                           RD, L1-L3, MO, S0 and the brain mask) is resampled to T1w, FreeSurfer T1 (space-FST1w)
#                           and standard (MNI) space with QC figures and an HTML report; adds AD and RD maps
# Modified on 2 September 2025 - adapt for fmriprep output
VERSION = '3.0.0'
DATE = '16 December 2026'

import argparse
import copy
import json
import os
import sys
from glob import glob


#setup cli arguments
parser = argparse.ArgumentParser(description="Compute the extra DTI maps (AD, RD) from the dtifit eigenvalues, register the dtifit S0 to the fMRIPrep/sMRIPrep preprocessed T1w with FSL FLIRT, and resample every scalar DTI map to T1w, FreeSurfer T1 (space-FST1w) and standard space, with QC figures and an HTML report.")
parser.add_argument('-i','--in-file', required=True, action='store', dest='IN_FILE', help="fullpath to the dtifit S0 image (<...>_dwi_S0.nii.gz) in derivatives/sub-<label>/ses-<label>/dwi")
parser.add_argument('-d','--data-dir', required=True, action='store', dest='DATA_DIR', help="fullpath to the project's data directory (project's 'dataDir' credential)")
parser.add_argument('-c','--control-file', action='store', dest='CONTROL_FILE', default=None, help="fullpath to the project's dti_flirt_input.json control file (optional; the defaults below are used for anything it leaves out)")
parser.add_argument('--overwrite', action='store_true', dest='OVERWRITE', default=False, help="overwrite existing outputs")
parser.add_argument('--progress', action='store_true', dest='progress', default=False, help="verbose mode")


#scalar dtifit maps (and the extra maps computed here) carried to every space with the S0 registration.
#V1-V3 and the tensor are not resampled: vectors and tensors must be reoriented, not only interpolated.
DTI_MAPS = ['FA', 'MD', 'AD', 'RD', 'L1', 'L2', 'L3', 'MO']

#defaults for a DTI control file; anything given in <project>_dti_flirt_input.json replaces these
DTI_DEFAULTS = {
    'anatomy_source': 'nipreps',
    'nipreps_dir': 'derivatives',
    'interpolation': 'linear',
    'main_image_params': {
        'input_bids_location': 'derivatives',
        'input_bids_labels': {'suffix': 'S0', 'extension': 'nii.gz'},
        'output_bids_location': 'dwi',
        'output_bids_labels': {},
    },
    'maps': DTI_MAPS,
    'brain_mask_labels': {'description': 'iout-tmean-brain', 'suffix': 'mask'},
    'flirt_params': {'cost': 'corratio', 'dof': 6, 'searchr_x': [-30, 30], 'searchr_y': [-30, 30], 'searchr_z': [-30, 30]},
    'reference_params': {'use_brain': True},
    'standard_params': [{'space': 'MNI152NLin2009cAsym', 'resolution': '2'}],
    'freesurfer': {'subjects_dir': os.path.join('derivatives', 'sourcedata', 'freesurfer')},
    'qc': {'slices': 7},
}


def load_dti_control_file(control_file: str=None) -> dict:
    """
    Read a DTI FLIRT control file (optional) and fill in the DTI defaults.

    Top-level keys replace the defaults; ``main_image_params`` is merged key by key.

    :param control_file: fullpath to <project>_dti_flirt_input.json, defaults to None (all defaults)
    :type control_file: str, optional

    :return: control parameters
    :rtype: dict
    """
    params = copy.deepcopy(DTI_DEFAULTS)
    if control_file:
        with open(control_file) as j:
            user = json.load(j)
        main = user.pop('main_image_params', {})
        params.update(user)
        params['main_image_params'].update(main)
    return params


def compute_dti_metrics(l1_file: str, overwrite: bool=False, progress: bool=False) -> list:
    """
    Write axial diffusivity (AD = L1) and radial diffusivity (RD = (L2 + L3) / 2) next to the dtifit outputs.

    :param l1_file: fullpath to the dtifit ``<base>_L1.nii.gz``; ``<base>_L2`` and ``<base>_L3`` must be beside it
    :type l1_file: str

    :param overwrite: rewrite maps that already exist, defaults to False
    :type overwrite: bool, optional

    :return: fullpaths to the AD and RD maps
    :rtype: list
    """
    import nibabel as nib
    import numpy as np
    from wsuconnect.support_tools.flirt import _save
    base = l1_file[:-len('_L1.nii.gz')]
    ad, rd = base + '_AD.nii.gz', base + '_RD.nii.gz'
    if not overwrite and os.path.isfile(ad) and os.path.isfile(rd):
        return [ad, rd]
    l1 = nib.load(l1_file)
    hdr = l1.header.copy()
    hdr.set_data_dtype(np.float32)
    l2 = np.asanyarray(nib.load(base + '_L2.nii.gz').dataobj, dtype=np.float32)
    l3 = np.asanyarray(nib.load(base + '_L3.nii.gz').dataobj, dtype=np.float32)
    _save(nib.Nifti1Image(np.asanyarray(l1.dataobj, dtype=np.float32), l1.affine, hdr), ad)
    _save(nib.Nifti1Image((l2 + l3) / 2, l1.affine, hdr), rd)
    if progress:
        print(f"Wrote {os.path.basename(ad)} and {os.path.basename(rd)}")
    return [ad, rd]


def flirt_params_for(in_file: str, params: dict) -> dict:
    """
    Build the support_tools/flirt.py control parameters for one dtifit S0: every map in ``maps`` and the brain
    mask become secondary images, matched on the S0's acquisition and direction labels.
    """
    from wsuconnect.support_tools.flirt import parse_bids
    labels = parse_bids(in_file)
    same = {k: labels[k] for k in ('acquisition', 'direction', 'run') if k in labels}
    p = {k: copy.deepcopy(v) for k, v in params.items() if k not in ('maps', 'brain_mask_labels')}
    secs = [{'input_bids_labels': {**same, 'suffix': m}} for m in params['maps']]
    if params.get('brain_mask_labels'):
        secs.append({'input_bids_labels': {**same, **params['brain_mask_labels']},
                     'output_bids_labels': {'description': 'brain', 'suffix': 'mask'},
                     'interpolation': 'nearest'})
    p['secondary_image_params'] = secs + p.get('secondary_image_params', [])
    return p


def find_dti_inputs(data_dir: str, params: dict, subjects: list=None) -> list:
    """
    Find every dtifit S0 in derivatives/sub-*/[ses-*/]dwi (not the space-<label> outputs of earlier runs).
    """
    from wsuconnect.support_tools.flirt import find_inputs
    return find_inputs(data_dir, params, subjects)


# ******************* MAIN FUNCTION ********************
def dti_flirt(IN_FILE: str, DATA_DIR: str, CONTROL_FILE: str=None, overwrite: bool=False, progress: bool=False) -> str:
    """
    Register one DTI session to the T1w and carry all scalar DTI maps to T1w, FreeSurfer T1 and standard space.

    Steps:

    1. compute AD and RD from the dtifit eigenvalues (:func:`compute_dti_metrics`)
    2. FLIRT the dtifit S0 (already brain masked by dtifit) to the nipreps ``desc-preproc_T1w`` brain
    3. resample S0, FA, MD, AD, RD, L1, L2, L3, MO and the brain mask (nearest neighbour) with one
       interpolation each to ``space-T1w``, ``space-FST1w`` (FreeSurfer ``T1.mgz`` grid, for
       connect_compute_segstats) and each standard space (fMRIPrep ``from-T1w_to-<space>_mode-image_xfm.h5``)
    4. write QC figures, metrics and ``<...>_desc-flirt_S0.html``

    See :func:`wsuconnect.support_tools.flirt.flirt` for the registration itself.

    :param IN_FILE: fullpath to the dtifit S0 image
    :type IN_FILE: str

    :param DATA_DIR: fullpath to the project's data directory (project's 'dataDir' credential)
    :type DATA_DIR: str

    :param CONTROL_FILE: fullpath to the project's dti_flirt_input.json, defaults to None (DTI defaults)
    :type CONTROL_FILE: str, optional

    :param overwrite: overwrite existing outputs, defaults to False
    :type overwrite: bool, optional

    :param progress: verbose mode, defaults to False
    :type progress: bool, optional

    :return: fullpath to the HTML report, or None if the image was skipped
    :rtype: str
    """
    from wsuconnect.support_tools.flirt import flirt

    if progress:
        print(f"dti_flirt.py version {VERSION} dated {DATE}")
    params = load_dti_control_file(CONTROL_FILE)

    #extra maps from the eigenvalues
    l1 = IN_FILE.replace('_S0.nii.gz', '_L1.nii.gz')
    if os.path.isfile(l1):
        compute_dti_metrics(l1, overwrite=overwrite, progress=progress)
    else:
        print(f"WARNING: {l1} not found, AD and RD not computed")

    #the per-session control file goes in the session's output folder (bind-mounted project storage), never in
    #the container's or condor's local scratch; it is kept as a record of the settings used
    from wsuconnect.support_tools.flirt import parse_bids, build_bids
    labels = parse_bids(IN_FILE)
    outDir = os.path.join(os.path.abspath(DATA_DIR), 'derivatives', f"sub-{labels['subject']}",
                          *([f"ses-{labels['session']}"] if labels.get('session') else []),
                          params['main_image_params']['output_bids_location'])
    os.makedirs(outDir, exist_ok=True)
    keep = {k: v for k, v in labels.items() if k in ('subject', 'session', 'acquisition', 'direction', 'run')}
    sessionControl = os.path.join(outDir, build_bids({**keep, 'description': 'flirtinput', 'suffix': 'S0', 'extension': 'json'}))
    with open(sessionControl, 'w') as fp:
        json.dump(flirt_params_for(IN_FILE, params), fp, indent=4)
    return flirt(IN_FILE, DATA_DIR, sessionControl, overwrite=overwrite, progress=progress)


if __name__ == '__main__':
    """
    The entry point of this program for command-line utilization.
    """
    options = parser.parse_args()
    try:
        dti_flirt(options.IN_FILE, options.DATA_DIR, options.CONTROL_FILE, overwrite=options.OVERWRITE, progress=options.progress)
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
