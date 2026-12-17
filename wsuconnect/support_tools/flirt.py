#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Copywrite: Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 26 Jan 2021
#
# Modified on 16 Dec 2026 - rewritten to use fMRIPrep/sMRIPrep/ASLPrep anatomical outputs:
#                           FLIRT to the preprocessed T1w, then one resampling step
#                           (nitransforms) to T1w and standard space, plus QC figures/report
# Modified on 15 Nov 2024 - implementation of nipype workflow and nodes
# Modified on 29 Sept 2023 - add support for antspynet brain segmentation
# Modified on 26 April 2023 - update to WSU
# Modified on 26 Jan 2021
VERSION = '4.0.0'
DATE = '16 December 2026'

import argparse
import json
import os
import subprocess
import sys
from glob import glob


parser = argparse.ArgumentParser(description="Register an image to the fMRIPrep/sMRIPrep/ASLPrep preprocessed T1w with FSL FLIRT, apply the registration to the main image and any secondary images, carry them to standard space with the nipreps T1w-to-standard transform, and write QC figures and an HTML report.")
parser.add_argument('-i','--in-file', required=True, action='store', dest='IN_FILE', help="fullpath to the main (moving) NIfTI image")
parser.add_argument('-d','--data-dir', required=True, action='store', dest='DATA_DIR', help="fullpath to the project's data directory (project's 'dataDir' credential)")
parser.add_argument('-c','--control-file', required=True, action='store', dest='CONTROL_FILE', help="fullpath to the project's <image_type>_flirt_input.json control file")
parser.add_argument('--overwrite', action='store_true', dest='OVERWRITE', default=False, help="overwrite existing outputs")
parser.add_argument('--progress', action='store_true', dest='progress', default=False, help="verbose mode")


# ******************* BIDS FILENAMES ********************
#entities in the order required by the BIDS specification (from/to/mode are the nipreps transform entities)
_ENTITIES = [('subject','sub'), ('session','ses'), ('task','task'), ('acquisition','acq'), ('ceagent','ce'),
             ('reconstruction','rec'), ('direction','dir'), ('run','run'), ('echo','echo'), ('part','part'),
             ('process','proc'), ('space','space'), ('cohort','cohort'), ('resolution','res'), ('density','den'),
             ('from','from'), ('to','to'), ('mode','mode'), ('description','desc')]
_KEY2NAME = {k: n for n, k in _ENTITIES}

#FLIRT parameter names (nipype names are accepted so older control files still work)
_FLIRT_ARGS = {'cost': '-cost', 'cost_func': '-searchcost', 'searchcost': '-searchcost', 'dof': '-dof',
               'bins': '-bins', 'interp': '-interp', 'searchr_x': '-searchrx', 'searchr_y': '-searchry',
               'searchr_z': '-searchrz', 'searchrx': '-searchrx', 'searchry': '-searchry', 'searchrz': '-searchrz',
               'coarse_search': '-coarsesearch', 'fine_search': '-finesearch', 'no_search': '-nosearch'}

#interpolation name -> spline order for nitransforms
_DATA_DIR = None

_ORDER = {'nearest': 0, 'nearestneighbour': 0, 'linear': 1, 'trilinear': 1, 'cubic': 3, 'spline': 3}

_DEFAULTS = {
    'nipreps_dir': 'derivatives',
    'interpolation': 'cubic',
    'reference_params': {'use_brain': True},
    'standard_params': [{'space': 'MNI152NLin2009cAsym', 'resolution': '2'}],
    'flirt_params': {'cost': 'corratio', 'dof': 6, 'searchr_x': [-30, 30], 'searchr_y': [-30, 30], 'searchr_z': [-30, 30]},
    'qc': {'slices': 7},
    'freesurfer': {'subjects_dir': os.path.join('derivatives', 'sourcedata', 'freesurfer')},
}


def parse_bids(filename: str) -> dict:
    """
    Split a BIDS filename into its entities, suffix and extension.

    :param filename: BIDS filename or fullpath
    :type filename: str

    :return: labels keyed by the long entity name (e.g. ``acquisition``), plus ``suffix`` and ``extension``
    :rtype: dict
    """
    base = os.path.basename(filename)
    stem, _, ext = base.partition('.')
    parts = stem.split('_')
    labels = {}
    if len(parts) > 1 and '-' not in parts[-1]:
        labels['suffix'] = parts.pop()
    for p in parts:
        if '-' in p:
            k, v = p.split('-', 1)
            labels[_KEY2NAME.get(k, k)] = v
    if ext:
        labels['extension'] = ext
    return labels


def build_bids(labels: dict) -> str:
    """
    Build a BIDS filename from entity labels, in the order the BIDS specification requires.

    :param labels: labels keyed by long entity name, plus ``suffix`` and ``extension``; ``None`` values are left out
    :type labels: dict

    :return: BIDS filename
    :rtype: str
    """
    known = {n for n, _ in _ENTITIES}
    parts = [f"{k}-{labels[n]}" for n, k in _ENTITIES if labels.get(n) not in (None, '')]
    #keep any entity this module does not know about, before desc
    extra = [f"{n}-{v}" for n, v in labels.items() if n not in known and n not in ('suffix', 'extension') and v not in (None, '')]
    if extra:
        idx = len(parts) - 1 if labels.get('description') else len(parts)
        parts[idx:idx] = extra
    name = '_'.join(parts)
    if labels.get('suffix'):
        name += '_' + labels['suffix']
    if labels.get('extension'):
        name += '.' + labels['extension'].lstrip('.')
    return name


def _is_output(filename: str, wanted: dict) -> bool:
    """True for files this module writes (resampled space-<label> images, desc-ref registration volumes),
    so they are not picked up as inputs when the inputs and outputs share a folder (e.g. derivatives/.../dwi)."""
    labels = parse_bids(filename)
    if 'space' in labels and 'space' not in wanted:
        return True
    return labels.get('description') in ('ref', 'refbrain') and 'description' not in wanted


def _matches(labels: dict, wanted: dict) -> bool:
    for k, v in wanted.items():
        if k == 'extension':
            if labels.get('extension', '').lstrip('.') != str(v).lstrip('.'):
                return False
        elif str(labels.get(k)) != str(v):
            return False
    return True


# ******************* CONTROL FILE ********************
def load_control_file(control_file: str) -> dict:
    """
    Read a FLIRT JSON control file and fill in defaults.

    :param control_file: fullpath to <project>_<image_type>_flirt_input.json
    :type control_file: str

    :return: control parameters
    :rtype: dict
    """
    with open(control_file) as j:
        params = json.load(j)
    if 'main_image_params' not in params:
        raise ValueError(f"{control_file} has no main_image_params")
    params.setdefault('anatomy_source', 'nipreps')
    if params['anatomy_source'] not in ('nipreps', 'fsl'):
        raise ValueError(f"anatomy_source must be 'nipreps' or 'fsl', not {params['anatomy_source']}")
    if params['anatomy_source'] == 'fsl':
        if 'fsl_anat_params' not in params:
            raise ValueError(f"{control_file}: anatomy_source 'fsl' needs fsl_anat_params")
        fa = params['fsl_anat_params']
        fa.setdefault('input_bids_location', 'rawdata')
        fa.setdefault('input_bids_labels', {'suffix': 'T1w'})
        fa['input_bids_labels'].setdefault('extension', 'nii.gz')
        fa.setdefault('bet', {'frac': 0.5, 'robust': True})
        fa.setdefault('flirt_params', {'cost': 'corratio', 'dof': 12, 'searchr_x': [-90, 90], 'searchr_y': [-90, 90], 'searchr_z': [-90, 90]})
        params.setdefault('standard_params', [{'space': 'MNI152NLin6Asym', 'resolution': '2', 'file': 'MNI152_T1_2mm_brain.nii.gz'}])
    for k, v in _DEFAULTS.items():
        params.setdefault(k, v)
    if isinstance(params['standard_params'], dict):
        params['standard_params'] = [params['standard_params']]
    if isinstance(params.get('secondary_image_params'), dict):
        params['secondary_image_params'] = [params['secondary_image_params']]
    params.setdefault('secondary_image_params', [])
    main = params['main_image_params']
    main.setdefault('input_bids_location', 'rawdata')
    main.setdefault('output_bids_location', main['input_bids_labels'].get('suffix', 'flirt'))
    main.setdefault('output_bids_labels', {})
    main['input_bids_labels'].setdefault('extension', 'nii.gz')
    return params


def find_inputs(data_dir: str, params: dict, subjects: list=None) -> list:
    """
    Find every main (moving) image that matches the control file's main_image_params.

    :param data_dir: fullpath to the project's data directory
    :type data_dir: str

    :param params: control parameters from :func:`load_control_file`
    :type params: dict

    :param subjects: only search these subjects (with or without the sub- prefix), defaults to None (all)
    :type subjects: list, optional

    :return: sorted fullpaths of the main images
    :rtype: list
    """
    main = params['main_image_params']
    root = os.path.join(data_dir, main['input_bids_location'])
    subs = ['sub-' + s.removeprefix('sub-') for s in subjects] if subjects else ['sub-*']
    suffix = main['input_bids_labels'].get('suffix', '*')
    files = []
    for s in subs:
        files += glob(os.path.join(root, s, '**', f"*_{suffix}.nii*"), recursive=True)
    out = []
    for f in sorted(set(files)):
        if not _matches(parse_bids(f), main['input_bids_labels']):
            continue
        if _is_output(f, main['input_bids_labels']):
            continue
        if any(x in f for x in main.get('exclusion_list', [])):
            continue
        if not all(x in f for x in main.get('inclusion_list', [])):
            continue
        out.append(f)
    return out


#cerebral white matter labels: FreeSurfer LUT (aparc+aseg / aseg) and the nipreps tissue dseg (1 GM, 2 WM, 3 CSF)
_WM_LABELS = {'aparcaseg': [2, 41], 'aseg': [2, 41], 'tissue': [2]}


def _pick_dseg(d: str, prefix: str, nospace: bool=True):
    """
    Choose the segmentation for the QC white matter outline: ``desc-aparcaseg_dseg`` first, then
    ``desc-aseg_dseg``, then the nipreps tissue ``_dseg`` (no desc).

    :return: (fullpath, white matter labels), or None
    :rtype: tuple
    """
    def _ok(f):
        return not (nospace and '_space-' in os.path.basename(f))
    for desc in ('aparcaseg', 'aseg'):
        f = [x for x in sorted(glob(os.path.join(d, f"{prefix}_desc-{desc}_dseg.nii.gz"))) if _ok(x)]
        if f:
            return f[0], _WM_LABELS[desc]
    f = [x for x in sorted(glob(os.path.join(d, f"{prefix}_dseg.nii.gz"))) if _ok(x) and '_desc-' not in os.path.basename(x)]
    return (f[0], _WM_LABELS['tissue']) if f else None


def find_anat(data_dir: str, nipreps_dir: str, subject: str, session: str=None, spaces: list=None) -> dict:
    """
    Locate the fMRIPrep/sMRIPrep/ASLPrep anatomical outputs for one subject (and session).

    Searches ``sub-<label>/ses-<label>/anat`` first, then ``sub-<label>/anat`` (subject-level or longitudinal
    anatomy), then a single ``sub-<label>/ses-*/anat`` folder.

    :param data_dir: fullpath to the project's data directory
    :type data_dir: str

    :param nipreps_dir: nipreps output directory, relative to data_dir (e.g. ``derivatives``)
    :type nipreps_dir: str

    :param subject: subject label, without sub-
    :type subject: str

    :param session: session label, without ses-, defaults to None
    :type session: str, optional

    :param spaces: standard spaces (dicts with ``space`` and optional ``resolution``) to find transforms for
    :type spaces: list, optional

    :return: ``t1w``, ``mask``, ``dseg`` (or None), ``anat_dir`` and ``standard`` (space -> dict with ``xfm`` and ``ref``)
    :rtype: dict
    """
    root = os.path.join(data_dir, nipreps_dir, f"sub-{subject}")
    dirs = []
    if session:
        dirs.append(os.path.join(root, f"ses-{session}", 'anat'))
    dirs.append(os.path.join(root, 'anat'))
    sesDirs = sorted(glob(os.path.join(root, 'ses-*', 'anat')))
    if len(sesDirs) == 1:
        dirs.append(sesDirs[0])

    def _one(d, pattern, nospace=True):
        f = [x for x in sorted(glob(os.path.join(d, pattern))) if not (nospace and '_space-' in os.path.basename(x))]
        if len(f) > 1:
            print(f"WARNING: {len(f)} files match {pattern} in {d}, using {f[0]}")
        return f[0] if f else None

    for d in dirs:
        t1w = _one(d, f"sub-{subject}*_desc-preproc_T1w.nii.gz")
        mask = _one(d, f"sub-{subject}*_desc-brain_mask.nii.gz")
        if not (t1w and mask):
            continue
        out = {'anat_dir': d, 't1w': t1w, 'mask': mask,
               'dseg': _pick_dseg(d, f"sub-{subject}*"), 'standard': {}}
        for sp in spaces or []:
            space = sp['space']
            xfm = _one(d, f"sub-{subject}*_from-T1w_to-{space}_mode-image_xfm.h5", nospace=False)
            res = sp.get('resolution')
            resStr = f"_res-{res}" if res else ''
            ref = sp.get('reference') or _one(d, f"sub-{subject}*_space-{space}{resStr}_desc-preproc_T1w.nii.gz", nospace=False)
            stdMask = _one(d, f"sub-{subject}*_space-{space}{resStr}_desc-brain_mask.nii.gz", nospace=False)
            stdDseg = _pick_dseg(d, f"sub-{subject}*_space-{space}{resStr}", nospace=False)
            out['standard'][space] = {'xfm': xfm, 'ref': ref, 'mask': stdMask, 'dseg': stdDseg, 'resolution': res}
        return out
    return None


def find_freesurfer(data_dir: str, subjects_dir: str, subject: str, session: str=None, anat_dir: str=None) -> dict:
    """
    Locate the FreeSurfer conformed T1 (``mri/T1.mgz``, the grid of aparc+aseg.mgz) and the nipreps
    ``from-T1w_to-fsnative_mode-image_xfm.txt`` for one subject (and session).

    The FreeSurfer subject folder is chosen like the anatomy in :func:`find_anat`: a folder named for this
    session (e.g. ``sub-01_ses-1``) first, then ``sub-01``, then the subject's only folder.

    :param data_dir: fullpath to the project's data directory
    :type data_dir: str

    :param subjects_dir: FreeSurfer SUBJECTS_DIR, relative to data_dir (e.g. ``derivatives/sourcedata/freesurfer``)
    :type subjects_dir: str

    :param subject: subject label, without sub-
    :type subject: str

    :param session: session label, without ses-, defaults to None
    :type session: str, optional

    :param anat_dir: the nipreps anat folder used for this image (from :func:`find_anat`), defaults to None
    :type anat_dir: str, optional

    :return: ``t1`` (T1.mgz), ``subject_dir`` and ``xfm`` (or None), or None if no FreeSurfer T1.mgz is found
    :rtype: dict
    """
    root = os.path.join(data_dir, subjects_dir)
    cands = sorted(d for d in glob(os.path.join(root, f"sub-{subject}*")) if os.path.isfile(os.path.join(d, 'mri', 'T1.mgz'))
                   and (os.path.basename(d) == f"sub-{subject}" or os.path.basename(d).startswith(f"sub-{subject}_")))
    fsDir = None
    if session:
        fsDir = next((d for d in cands if f"ses-{session}" in os.path.basename(d)), None)
    if not fsDir:
        fsDir = next((d for d in cands if os.path.basename(d) == f"sub-{subject}"), None)
    if not fsDir and len(cands) == 1:
        fsDir = cands[0]
    if not fsDir:
        return None
    xfm = None
    if anat_dir:
        f = sorted(glob(os.path.join(anat_dir, f"sub-{subject}*_from-T1w_to-fsnative_mode-image_xfm.txt")))
        xfm = f[0] if f else None
    return {'subject_dir': fsDir, 't1': os.path.join(fsDir, 'mri', 'T1.mgz'), 'xfm': xfm}


def fsl_anat(data_dir: str, params: dict, subject: str, session: str=None, overwrite: bool=False, progress: bool=False) -> dict:
    """
    Prepare the T1w and its standard-space registration without fMRIPrep/sMRIPrep/ASLPrep
    (``"anatomy_source": "fsl"``): find the T1w, run BET on it (unless ``bet`` is false, for a T1w that is
    already brain extracted) and FLIRT the brain to each FSL standard image in ``standard_params``.

    Outputs go to ``derivatives/sub-<label>[/ses-<label>]/anat`` and are reused by later images of the same
    subject/session unless overwrite is set.

    :param data_dir: fullpath to the project's data directory
    :type data_dir: str

    :param params: control parameters from :func:`load_control_file`
    :type params: dict

    :param subject: subject label, without sub-
    :type subject: str

    :param session: session label, without ses-, defaults to None
    :type session: str, optional

    :return: the same dictionary as :func:`find_anat` (standard transforms are ITK affines)
    :rtype: dict
    """
    import nibabel as nib
    import numpy as np
    fa = params['fsl_anat_params']
    root = os.path.join(data_dir, fa['input_bids_location'], f"sub-{subject}")
    want = dict(fa['input_bids_labels'])
    suffix = want.get('suffix', 'T1w')

    def _search(d):
        return [f for f in sorted(glob(os.path.join(d, '**', f"*_{suffix}.nii*"), recursive=True))
                if '_space-' not in os.path.basename(f) and _matches(parse_bids(f), want)]
    t1 = _search(os.path.join(root, f"ses-{session}")) if session else []
    if not t1:
        allT1 = _search(root)
        sessions = {parse_bids(f).get('session') for f in allT1}
        t1 = allT1 if len(sessions) == 1 else []
    if not t1:
        return None
    if len(t1) > 1:
        print(f"WARNING: {len(t1)} T1w images match {want}, using {t1[0]}")
    t1 = t1[0]
    t1Labels = parse_bids(t1)
    t1Ses = t1Labels.get('session')
    anatDir = os.path.join(data_dir, 'derivatives', f"sub-{subject}", *([f"ses-{t1Ses}"] if t1Ses else []), 'anat')
    os.makedirs(anatDir, exist_ok=True)
    base = {k: v for k, v in t1Labels.items() if k in ('subject', 'session', 'acquisition', 'reconstruction', 'run')}
    if progress:
        print(f"T1w (FSL mode): {t1}")

    brain = os.path.join(anatDir, build_bids({**base, 'description': 'brain', 'suffix': 'T1w', 'extension': 'nii.gz'}))
    mask = os.path.join(anatDir, build_bids({**base, 'description': 'brain', 'suffix': 'mask', 'extension': 'nii.gz'}))
    if fa['bet']:
        if overwrite or not (os.path.isfile(brain) and os.path.isfile(mask)):
            run_bet(t1, brain, fa['bet'], mask_file=mask, progress=progress)
        head = t1
    else:
        #the input is already brain extracted: the mask is everything non-zero
        brain, head = t1, t1
        if overwrite or not os.path.isfile(mask):
            img = nib.load(t1)
            _save(nib.Nifti1Image((np.asanyarray(img.dataobj) != 0).astype(np.uint8), img.affine), mask)

    out = {'anat_dir': anatDir, 't1w': head, 'brain': brain, 'mask': mask, 'dseg': None, 'standard': {}}
    fsldir = os.environ.get('FSLDIR', '')
    for sp in params['standard_params']:
        space, res = sp['space'], sp.get('resolution')
        ref = sp.get('file') or sp.get('reference')
        if not ref:
            print(f"WARNING: standard_params entry for {space} has no 'file' (needed with anatomy_source 'fsl'), skipping")
            continue
        if not os.path.isabs(ref):
            ref = os.path.join(fsldir, 'data', 'standard', ref)
        if not os.path.isfile(ref):
            print(f"WARNING: standard image not found, skipping {space}: {ref}")
            continue
        xfmLabels = {**base, 'from': 'T1w', 'to': space, 'mode': 'image', 'suffix': 'xfm'}
        mat = os.path.join(anatDir, build_bids({**xfmLabels, 'extension': 'mat'}))
        txt = os.path.join(anatDir, build_bids({**xfmLabels, 'extension': 'txt'}))
        if overwrite or not os.path.isfile(txt):
            if progress:
                print(f"FLIRT T1w -> {space}")
            run_flirt(brain, ref, mat, fa['flirt_params'], progress=progress)
            xfm = fsl_to_itk(mat, brain, ref, txt)
            #T1w brain in standard space, for QC
            resample(brain, [xfm], ref, os.path.join(anatDir, build_bids({**base, 'space': space, 'resolution': res, 'description': 'brain', 'suffix': 'T1w', 'extension': 'nii.gz'})), 3)
        stdMask = ref.replace('.nii.gz', '_mask.nii.gz')
        out['standard'][space] = {'xfm': txt, 'ref': ref, 'mask': stdMask if os.path.isfile(stdMask) else None, 'dseg': None, 'resolution': res}
    return out


def _templateflow_ref(space: str, resolution: str=None) -> str:
    """Fallback standard-space grid from TemplateFlow when the nipreps space-<space> T1w is missing."""
    try:
        #keep TemplateFlow's cache on the shared storage unless TEMPLATEFLOW_HOME is already set
        os.environ.setdefault('TEMPLATEFLOW_HOME', os.path.join(_DATA_DIR or '.', 'code', 'templateflow'))
        from templateflow import api as tflow
        kw = {'suffix': 'T1w', 'desc': None, 'extension': '.nii.gz'}
        if resolution:
            kw['resolution'] = int(resolution)
        f = tflow.get(space, **kw)
        f = f[0] if isinstance(f, list) else f
        return str(f) if f else None
    except Exception as e:
        print(f"WARNING: could not get {space} from TemplateFlow: {e}")
        return None


# ******************* IMAGE HELPERS ********************
def _run(cmd: list, progress: bool=False):
    if progress:
        print('\t' + ' '.join(str(c) for c in cmd))
    env = dict(os.environ)
    env.setdefault('FSLOUTPUTTYPE', 'NIFTI_GZ')
    subprocess.run([str(c) for c in cmd], check=True, env=env)


def run_bet(in_file: str, out_file: str, opts: dict=None, mask_file: str=None, progress: bool=False) -> str:
    """
    Brain extraction with FSL's bet2 binary. FSL's ``bet`` wrapper script needs ``dc``, which is not in
    every container, so its robust (-R) mode is done here: bet2 is re-run centred on the centre of gravity of
    the previous result until the centre moves less than 1 voxel (at most 10 times).

    :param in_file: fullpath to the image
    :type in_file: str

    :param out_file: fullpath to the brain-extracted output (.nii.gz)
    :type out_file: str

    :param opts: ``frac`` (default 0.5), ``robust`` (default True), ``vertical_gradient`` (default 0)
    :type opts: dict, optional

    :param mask_file: fullpath to write the binary brain mask to, defaults to None (no mask)
    :type mask_file: str, optional

    :return: out_file
    :rtype: str
    """
    import shutil
    import nibabel as nib
    import numpy as np
    opts = opts if isinstance(opts, dict) else {}
    bet2 = shutil.which('bet2') or os.path.join(os.environ.get('FSLDIR', ''), 'bin', 'bet2')
    root = out_file[:-len('.nii.gz')] if out_file.endswith('.nii.gz') else out_file
    base = [bet2, in_file, root, '-f', opts.get('frac', 0.5)]
    if opts.get('vertical_gradient'):
        base += ['-g', opts['vertical_gradient']]
    if mask_file:
        base.append('-m')
    _run(base, progress)

    def _cog(f):
        d = np.asanyarray(nib.load(f).dataobj, dtype=np.float64)
        d[d < 0] = 0
        if d.sum() == 0:
            return None
        ijk = np.indices(d.shape)
        return np.array([(ijk[i] * d).sum() / d.sum() for i in range(3)])

    if opts.get('robust', True):
        cog = _cog(out_file)
        for _ in range(10):
            if cog is None:
                break
            _run(base + ['-c'] + [f"{c:.2f}" for c in cog], progress)
            new = _cog(out_file)
            if new is None or np.linalg.norm(new - cog) < 1:
                break
            cog = new
    if mask_file:
        os.replace(root + '_mask.nii.gz', mask_file)
    return out_file


def _save(img, out_file: str):
    """Write a NIfTI through a temporary name so a partial file is never left behind."""
    import nibabel as nib
    tmp = out_file.replace('.nii', f'_tmp{os.getpid()}.nii')
    nib.save(img, tmp)
    os.replace(tmp, out_file)


def _write_json(out_file: str, d: dict):
    with open(out_file, 'w') as fp:
        json.dump(d, fp, indent=4)


def _source(f: str, data_dir: str) -> str:
    rel = os.path.relpath(f, data_dir)
    top, _, rest = rel.partition(os.sep)
    return f"bids:{'raw' if top == 'rawdata' else top}:{rest}"


def extract_reference_volume(in_file: str, volume, out_file: str) -> str:
    """
    Make the 3D image used for registration from a 3D or 4D image.

    :param in_file: fullpath to the main image
    :type in_file: str

    :param volume: 0-based volume index, ``'center'``, ``'mean'`` or None (first volume)
    :type volume: int | str | None

    :param out_file: fullpath to the 3D output image
    :type out_file: str

    :return: out_file
    :rtype: str
    """
    import nibabel as nib
    import numpy as np
    img = nib.load(in_file)
    data = np.asanyarray(img.dataobj, dtype=np.float32)
    if data.ndim > 4:
        #some scanner exports put the volumes in the 5th dimension
        data = data.reshape(data.shape[:3] + (-1,))
    if data.ndim == 4:
        n = data.shape[3]
        if volume == 'mean':
            data = data.mean(axis=3)
        else:
            idx = n // 2 if volume == 'center' else int(volume or 0)
            if idx >= n:
                print(f"WARNING: volume {idx} requested but {in_file} has {n} volumes, using volume 0")
                idx = 0
            data = data[..., idx]
    hdr = img.header.copy()
    hdr.set_data_dtype(np.float32)
    out = nib.Nifti1Image(data, img.affine, hdr)
    out.header.set_xyzt_units('mm', 'sec')
    _save(out, out_file)
    return out_file


def philips_display_factor(in_file: str) -> float:
    """
    Factor that converts dcm2niix Philips "floating point" values to the values the scanner displays
    (e.g. APTw/MTRasym in percent): display = value x PhilipsRescaleSlope x PhilipsScaleSlope.

    Read from the image's JSON sidecar. Returns None when the sidecar says the image already holds display
    values (``UsePhilipsFloatNotDisplayScaling`` is not 1) or the slopes are missing.

    :param in_file: fullpath to the NIfTI image (its .json sidecar is read)
    :type in_file: str

    :return: scale factor, or None
    :rtype: float
    """
    side = in_file.split('.nii')[0] + '.json'
    if not os.path.isfile(side):
        print(f"WARNING: no JSON sidecar for {in_file}, cannot apply Philips display scaling")
        return None
    with open(side) as j:
        d = json.load(j)
    if int(d.get('UsePhilipsFloatNotDisplayScaling', 0)) != 1:
        print(f"Philips display scaling not needed: {os.path.basename(side)} does not set UsePhilipsFloatNotDisplayScaling to 1")
        return None
    rs, ss = d.get('PhilipsRescaleSlope'), d.get('PhilipsScaleSlope')
    if not rs or not ss:
        print(f"WARNING: PhilipsRescaleSlope/PhilipsScaleSlope missing in {side}, cannot apply Philips display scaling")
        return None
    return float(rs) * float(ss)


def split_volumes(in_file: str, out_files: list, factors: list=None) -> list:
    """
    Write each volume of a 4D (or 5D) image to its own 3D file, e.g. a Philips APTw export that holds
    the APTw/M0 image and the MTRasym map in one file.

    :param in_file: fullpath to the multi-volume image
    :type in_file: str

    :param out_files: one fullpath per volume, in volume order
    :type out_files: list

    :param factors: one multiplier per volume (None leaves that volume unchanged), defaults to None
    :type factors: list, optional

    :return: out_files
    :rtype: list
    """
    import nibabel as nib
    import numpy as np
    img = nib.load(in_file)
    data = np.asanyarray(img.dataobj, dtype=np.float32)
    data = data[..., None] if data.ndim == 3 else data.reshape(data.shape[:3] + (-1,))
    if data.shape[3] != len(out_files):
        raise ValueError(f"{in_file} has {data.shape[3]} volumes but volume_labels lists {len(out_files)}")
    hdr = img.header.copy()
    hdr.set_data_dtype(np.float32)
    for t, f in enumerate(out_files):
        vol = data[..., t] * factors[t] if factors and factors[t] else data[..., t]
        out = nib.Nifti1Image(vol, img.affine, hdr)
        out.header.set_xyzt_units('mm', 'sec')
        _save(out, f)
    return out_files


def _scale_image(in_file: str, out_file: str, factor: float) -> str:
    """Multiply every voxel of an image (any number of volumes) by factor."""
    import nibabel as nib
    import numpy as np
    img = nib.load(in_file)
    hdr = img.header.copy()
    hdr.set_data_dtype(np.float32)
    _save(nib.Nifti1Image(np.asanyarray(img.dataobj, dtype=np.float32) * factor, img.affine, hdr), out_file)
    return out_file


def mask_image(in_file: str, mask_file: str, out_file: str) -> str:
    """Multiply an image by a binary mask on the same grid."""
    import nibabel as nib
    import numpy as np
    img = nib.load(in_file)
    m = np.asanyarray(nib.load(mask_file).dataobj) > 0
    data = np.asanyarray(img.dataobj, dtype=np.float32) * m
    hdr = img.header.copy()
    hdr.set_data_dtype(np.float32)
    _save(nib.Nifti1Image(data, img.affine, hdr), out_file)
    return out_file


def run_flirt(in_file: str, ref_file: str, out_mat: str, flirt_params: dict, out_file: str=None, progress: bool=False) -> str:
    """
    Run FSL FLIRT to estimate the in_file -> ref_file registration.

    :param in_file: fullpath to the moving 3D image
    :type in_file: str

    :param ref_file: fullpath to the reference image (preprocessed T1w, optionally brain-masked)
    :type ref_file: str

    :param out_mat: fullpath to the output FLIRT .mat file
    :type out_mat: str

    :param flirt_params: FLIRT options (``cost``, ``searchcost``/``cost_func``, ``dof``, ``bins``, ``searchr_x`` ...)
    :type flirt_params: dict

    :param out_file: fullpath to the resampled output from FLIRT itself, defaults to None (none written)
    :type out_file: str, optional

    :return: out_mat
    :rtype: str
    """
    cmd = ['flirt', '-in', in_file, '-ref', ref_file, '-omat', out_mat]
    if out_file:
        cmd += ['-out', out_file]
    for k, v in flirt_params.items():
        if k not in _FLIRT_ARGS:
            print(f"WARNING: FLIRT parameter {k} not supported, ignored")
            continue
        if isinstance(v, bool):
            if v:
                cmd.append(_FLIRT_ARGS[k])
        elif isinstance(v, (list, tuple)):
            cmd += [_FLIRT_ARGS[k]] + list(v)
        else:
            cmd += [_FLIRT_ARGS[k], v]
    _run(cmd, progress)
    return out_mat


def fsl_to_itk(fsl_mat: str, moving: str, reference: str, out_file: str):
    """
    Convert a FLIRT matrix to an ITK/ANTs affine (.txt) and return it as a nitransforms Affine.

    :param fsl_mat: fullpath to the FLIRT .mat file
    :param moving: fullpath to the FLIRT -in image
    :param reference: fullpath to the FLIRT -ref image
    :param out_file: fullpath to the ITK .txt output
    """
    import nitransforms as nt
    xfm = nt.linear.load(fsl_mat, fmt='fsl', reference=reference, moving=moving)
    xfm.reference = reference
    xfm.to_filename(out_file, fmt='itk')
    return xfm


def resample(in_file: str, transforms: list, reference: str, out_file: str, order: int=3) -> str:
    """
    Resample in_file onto the reference grid through a chain of transforms, in one interpolation step.

    :param in_file: fullpath to a 3D or 4D image
    :type in_file: str

    :param transforms: nitransforms transforms, ordered from the reference space to the moving space
        (e.g. ``[T1w->MNI .h5, image->T1w affine]`` for standard space)
    :type transforms: list

    :param reference: fullpath to the output grid
    :type reference: str

    :param out_file: fullpath to the output image
    :type out_file: str

    :param order: spline order (0 nearest, 1 linear, 3 cubic), defaults to 3
    :type order: int, optional

    :return: out_file
    :rtype: str
    """
    import nibabel as nib
    import numpy as np
    import nitransforms as nt
    from scipy import ndimage as ndi
    chain = nt.manip.TransformChain(transforms) if len(transforms) > 1 else transforms[0]
    ref = nib.load(reference)
    img = nib.load(in_file)
    shape = ref.shape[:3]

    #map every reference voxel to the moving image once, then sample each volume
    ijk = np.indices(shape, dtype=np.float32).reshape(3, -1).T
    xyz = nib.affines.apply_affine(ref.affine, ijk)
    del ijk
    moved = np.asarray(chain.map(xyz), dtype=np.float64)
    vox = nib.affines.apply_affine(np.linalg.inv(img.affine), moved).T
    del xyz, moved

    data = np.asanyarray(img.dataobj, dtype=np.float32)
    vols = data[..., None] if data.ndim == 3 else data.reshape(data.shape[:3] + (-1,))
    out = np.zeros(shape + (vols.shape[3],), dtype=np.float32)
    for t in range(vols.shape[3]):
        out[..., t] = ndi.map_coordinates(vols[..., t], vox, order=order, mode='constant', cval=0.0,
                                          prefilter=order > 1).reshape(shape)
    if data.ndim == 3:
        out = out[..., 0]
    if isinstance(ref, nib.Nifti1Image):
        hdr = ref.header.copy()
        hdr.set_data_dtype(np.float32)
        out = nib.Nifti1Image(out, ref.affine, hdr)
    else:
        #e.g. FreeSurfer .mgz reference: keep its grid, write NIfTI
        out = nib.Nifti1Image(out, ref.affine)
    out.header.set_xyzt_units('mm', 'sec')
    if data.ndim == 4:
        out.header['pixdim'][4] = img.header['pixdim'][4]
    _save(out, out_file)
    return out_file


# ******************* QC ********************
def _robust_range(data, mask=None):
    import numpy as np
    v = data[mask] if mask is not None else data[data != 0]
    v = v[np.isfinite(v)]
    if v.size == 0:
        return 0, 1
    return float(np.percentile(v, 2)), float(np.percentile(v, 98))


def registration_metrics(moving_file: str, ref_file: str, mask_file: str=None) -> dict:
    """
    Similarity between a registered image and its reference, inside the reference brain mask.

    :return: ``correlation`` (Pearson r), ``nmi`` (normalized mutual information, 1 = independent, 2 = identical)
        and ``coverage`` (fraction of the brain mask inside the moving image's field of view)
    :rtype: dict
    """
    import nibabel as nib
    import numpy as np
    mov = np.asanyarray(nib.load(moving_file).dataobj, dtype=np.float32)
    if mov.ndim == 4:
        mov = mov[..., 0]
    ref = np.asanyarray(nib.load(ref_file).dataobj, dtype=np.float32)
    if mask_file:
        brain = np.asanyarray(nib.load(mask_file).dataobj) > 0
    else:
        #no mask: keep the bright head/brain, not the background (the median of a 256^3 T1.mgz is 0)
        brain = ref > 0.2 * np.percentile(ref[ref > 0], 98) if (ref > 0).any() else ref > 0
    fov = np.isfinite(mov) & (mov != 0)
    m = brain & fov
    out = {'coverage': round(float(m.sum() / max(brain.sum(), 1)), 4), 'correlation': None, 'nmi': None}
    if m.sum() < 100:
        return out
    a, b = mov[m], ref[m]
    out['correlation'] = round(float(np.corrcoef(a, b)[0, 1]), 4)
    h, _, _ = np.histogram2d(a, b, bins=64)
    p = h / h.sum()
    px, py = p.sum(axis=1), p.sum(axis=0)
    ent = lambda q: -np.sum(q[q > 0] * np.log(q[q > 0]))
    out['nmi'] = round(float((ent(px) + ent(py)) / ent(p)), 4)
    return out


def qc_figure(rows: list, contour_file: str, out_file: str, title: str, n_slices: int=7, cut_extent: str=None):
    """
    Save a PNG with one row per (image, display mode) and the same contour drawn on every row,
    so the alignment of the contour can be compared between the reference and the registered image.

    :param rows: list of (label, image file, cmap) tuples, or (label, image file, cmap, underlay file) to draw
        the image as a colored overlay on a grayscale underlay
    :param contour_file: fullpath to a binary image whose outline is drawn in red (e.g. the T1w white matter)
    :param out_file: fullpath to the PNG
    :param title: figure title
    :param n_slices: slices per row
    :param cut_extent: image whose non-zero extent limits the axial slices (e.g. a thin APT slab), defaults to None
    """
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import nibabel as nib
    import numpy as np
    from nilearn import plotting, image as nimg

    def _cuts(f, axis):
        img = nib.load(f)
        d = np.asanyarray(img.dataobj)
        if d.ndim == 4:
            d = d[..., 0]
        ijk = np.argwhere(np.isfinite(d) & (d != 0))
        if ijk.size == 0:
            return None
        xyz = nib.affines.apply_affine(img.affine, ijk)
        lo, hi = np.percentile(xyz[:, axis], [5, 95])
        return list(np.linspace(lo, hi, n_slices))

    modes = ['x', 'y', 'z']
    cuts = {}
    for i, mode in enumerate(modes):
        #x/y slices span the brain (contour); z slices span the registered image (APT and ASL are often slabs)
        src = (cut_extent or rows[-1][1]) if mode == 'z' else (contour_file or rows[0][1])
        cuts[mode] = _cuts(src, i) or n_slices

    fig, axes = plt.subplots(len(rows) * 3, 1, figsize=(2.0 * n_slices, 2.3 * 3 * len(rows)), facecolor='k')
    axes = np.atleast_1d(axes)
    a = 0
    for mode in modes:
        for row in rows:
            label, f, cmap = row[:3]
            underlay = row[3] if len(row) > 3 else None
            img = nimg.index_img(f, 0) if nib.load(f).ndim == 4 else nib.load(f)
            data = np.asanyarray(img.dataobj, dtype=np.float32)
            vmin, vmax = _robust_range(data)
            kw = dict(display_mode=mode, cut_coords=cuts[mode], axes=axes[a], black_bg=True, annotate=False,
                      draw_cross=False, title=f"{label} ({mode})")
            if underlay:
                #secondary maps: T1w underneath, map on top, transparent outside the map's field of view
                disp = plotting.plot_anat(underlay, dim=-0.5, colorbar=False, **kw)
                disp.add_overlay(img, cmap=cmap, vmin=vmin, vmax=vmax, threshold=1e-6, colorbar=False)
            else:
                disp = plotting.plot_img(img, cmap=cmap, vmin=vmin, vmax=vmax, colorbar=False, **kw)
            if contour_file:
                disp.add_contours(contour_file, levels=[0.5], colors='r', linewidths=0.8)
            a += 1
    fig.suptitle(title, color='w', fontsize=12)
    fig.savefig(out_file, dpi=80, facecolor='k', bbox_inches='tight')
    plt.close(fig)
    return out_file


def _binary(in_file: str, out_file: str, labels: list=None, ref_file: str=None) -> str:
    """Binary image from a mask, selected labels of a dseg, or (ref_file) resampled onto another grid."""
    import nibabel as nib
    import numpy as np
    img = nib.load(in_file)
    d = np.asanyarray(img.dataobj)
    if labels:
        m = np.isin(d, labels)
    elif np.unique(d).size <= 2:
        m = d > 0
    else:
        #an intensity image (template) rather than a mask: keep the bright head/brain, not background noise
        m = d > 0.2 * np.percentile(d[d > 0], 98)
    out = nib.Nifti1Image(m.astype(np.uint8), img.affine)
    if ref_file:
        from nilearn import image as nimg
        out = nimg.resample_to_img(out, ref_file, interpolation='nearest', force_resample=True, copy_header=True)
    nib.save(out, out_file)
    return out_file


def write_report(out_file: str, title: str, sections: list, metrics: dict, files: dict, info: dict):
    """Write a self-contained HTML report that links the QC figures with relative paths."""
    import html
    base = os.path.dirname(out_file)
    rows = ''.join(f"<tr><td>{html.escape(k)}</td><td>{html.escape(json.dumps(v))}</td></tr>" for k, v in info.items())
    mrows = ''
    for space, m in metrics.items():
        mrows += f"<tr><td>{html.escape(space)}</td>" + ''.join(f"<td>{'' if m.get(k) is None else m[k]}</td>" for k in ('correlation', 'nmi', 'coverage')) + '</tr>'
    frows = ''.join(f"<li>{html.escape(k)}: <code>{html.escape(os.path.relpath(v, base))}</code></li>" for k, v in files.items())
    figs = ''
    for heading, png, text in sections:
        figs += f"<h2>{html.escape(heading)}</h2><p>{html.escape(text)}</p><img src=\"{html.escape(os.path.relpath(png, base))}\">"
    doc = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>body{{font-family:sans-serif;margin:2em;max-width:1500px}} img{{width:100%;background:#000}}
table{{border-collapse:collapse}} td,th{{border:1px solid #ccc;padding:4px 8px;text-align:left}} code{{font-size:90%}}</style>
</head><body>
<h1>{html.escape(title)}</h1>
<h2>Registration metrics</h2>
<p>Computed inside the brain mask. Correlation and normalized mutual information (NMI, 1 = no shared information, 2 = identical)
are only comparable between scans of the same type; look for outliers across the project.
Coverage is the fraction of the brain mask inside the image's field of view.</p>
<table><tr><th>space</th><th>correlation</th><th>NMI</th><th>coverage</th></tr>{mrows}</table>
{figs}
<h2>Outputs</h2><ul>{frows}</ul>
<h2>Processing details</h2><table>{rows}</table>
</body></html>"""
    with open(out_file, 'w') as fp:
        fp.write(doc)
    return out_file


# ******************* MAIN FUNCTION ********************
def flirt(IN_FILE: str, DATA_DIR: str, CONTROL_FILE: str, overwrite: bool=False, progress: bool=False) -> str:
    """
    Register IN_FILE to the nipreps preprocessed T1w with FLIRT, then resample it and its secondary images
    to T1w and standard space and write QC figures and an HTML report.

    Steps:

    1. pick the registration volume from IN_FILE (``volume``) and optionally run BET on it (``bet``)
    2. FLIRT the volume to the nipreps ``desc-preproc_T1w`` (brain-masked with ``desc-brain_mask`` by default)
    3. convert the FLIRT matrix to an ITK affine
    4. resample IN_FILE and every secondary image to T1w space (affine only) and to each standard space
       (affine + nipreps ``from-T1w_to-<space>_mode-image_xfm.h5``) with one interpolation each
    5. write QC figures, metrics and ``<...>_desc-flirt_<suffix>.html``

    :param IN_FILE: fullpath to the main (moving) NIfTI image
    :type IN_FILE: str

    :param DATA_DIR: fullpath to the project's data directory (project's 'dataDir' credential)
    :type DATA_DIR: str

    :param CONTROL_FILE: fullpath to the project's <image_type>_flirt_input.json
    :type CONTROL_FILE: str

    :param overwrite: overwrite existing outputs, defaults to False
    :type overwrite: bool, optional

    :param progress: verbose mode, defaults to False
    :type progress: bool, optional

    :return: fullpath to the HTML report, or None if the image was skipped
    :rtype: str
    """
    import datetime
    import shutil
    import nitransforms as nt

    params = load_control_file(CONTROL_FILE)
    main = params['main_image_params']
    order = _ORDER[params['interpolation'].lower()]
    if progress:
        print(f"flirt.py version {VERSION} dated {DATE}, running @ {datetime.datetime.now():%m-%d-%Y %H:%M:%S}")
        print(f"Main image: {IN_FILE}")

    global _DATA_DIR
    IN_FILE = os.path.abspath(IN_FILE)
    DATA_DIR = os.path.abspath(DATA_DIR)
    _DATA_DIR = DATA_DIR
    if not os.path.isfile(IN_FILE):
        raise FileNotFoundError(IN_FILE)

    # ---------------- names ----------------
    inLabels = parse_bids(IN_FILE)
    sub, ses = inLabels['subject'], inLabels.get('session')
    outDir = os.path.join(DATA_DIR, 'derivatives', f"sub-{sub}", *([f"ses-{ses}"] if ses else []), main['output_bids_location'])
    figDir = os.path.join(outDir, 'figures')
    os.makedirs(figDir, exist_ok=True)

    def out_labels(labels: dict, overrides: dict, **kw) -> dict:
        d = {k: v for k, v in labels.items() if k != 'extension'}
        d.update(overrides)
        d.update(kw)
        return {k: v for k, v in d.items() if v is not None}

    mainOut = out_labels(inLabels, main['output_bids_labels'])
    suffix = mainOut.get('suffix', inLabels.get('suffix'))
    report = os.path.join(outDir, build_bids(out_labels(mainOut, {}, description='flirt', extension='html')))
    if os.path.isfile(report) and not overwrite:
        print(f"Report already exists, skipping (use --overwrite to redo): {report}")
        return None

    # ---------------- anatomy: nipreps outputs, or BET + FLIRT here ----------------
    if params['anatomy_source'] == 'fsl':
        anat = fsl_anat(DATA_DIR, params, sub, ses, overwrite=overwrite, progress=progress)
        if not anat:
            raise FileNotFoundError(f"no T1w matching {params['fsl_anat_params']['input_bids_labels']} for sub-{sub} in {params['fsl_anat_params']['input_bids_location']}")
    else:
        anat = find_anat(DATA_DIR, params['nipreps_dir'], sub, ses, params['standard_params'])
        if not anat:
            raise FileNotFoundError(f"no desc-preproc_T1w and desc-brain_mask for sub-{sub} under {os.path.join(DATA_DIR, params['nipreps_dir'])}; run fMRIPrep/sMRIPrep/ASLPrep first, or set \"anatomy_source\": \"fsl\"")
    if progress:
        print(f"T1w: {anat['t1w']}\nBrain mask: {anat['mask']}")

    # ---------------- secondary images ----------------
    secondaries = []
    for sp in params['secondary_image_params']:
        want = {k: v for k, v in inLabels.items() if k in ('subject', 'session', 'task', 'run', 'echo')}
        want.update(sp['input_bids_labels'])
        want.setdefault('extension', 'nii.gz')
        sec = [f for f in sorted(glob(os.path.join(os.path.dirname(IN_FILE), '*.nii*'))) if f != IN_FILE and _matches(parse_bids(f), want) and not _is_output(f, want)]
        if not sec:
            print(f"WARNING: no secondary image matching {want} next to {IN_FILE}, skipping it")
            continue
        if len(sec) > 1:
            print(f"WARNING: {len(sec)} secondary images match {want}, using {sec[0]}")
        secondaries.append((sec[0], sp))
        if progress:
            print(f"Secondary image: {sec[0]}")

    #scratch files stay in the (bind-mounted) output folder, never in the container's or node's /tmp or
    #HTCondor's /var/lib scratch; matplotlib's cache goes there too, since $HOME may not be writable in docker
    work = os.path.join(outDir, f".flirt_work_{os.getpid()}")
    os.makedirs(work, exist_ok=True)
    os.environ['MPLCONFIGDIR'] = os.path.join(work, 'matplotlib')
    files = {}
    try:
        # ---------------- 1. registration volume (+ BET) ----------------
        refVol = os.path.join(outDir, build_bids(out_labels(mainOut, {}, description='ref', extension='nii.gz')))
        extract_reference_volume(IN_FILE, main.get('volume'), refVol)
        files['registration volume'] = refVol
        movingForFlirt = refVol
        if main.get('bet'):
            betOut = os.path.join(outDir, build_bids(out_labels(mainOut, {}, description='refbrain', extension='nii.gz')))
            run_bet(refVol, betOut, main['bet'], progress=progress)
            movingForFlirt = betOut
            files['registration volume, brain extracted'] = betOut

        # ---------------- 2. FLIRT to the T1w ----------------
        if params['reference_params'].get('use_brain', True):
            t1Ref = anat.get('brain') or mask_image(anat['t1w'], anat['mask'], os.path.join(work, 'T1w_brain.nii.gz'))
        else:
            t1Ref = anat['t1w']
        xfmLabels = {k: v for k, v in mainOut.items() if k in ('subject', 'session', 'task', 'acquisition', 'direction', 'run')}
        xfmLabels.update({'from': f"{suffix}ref", 'to': 'T1w', 'mode': 'image', 'suffix': 'xfm'})
        fslMat = os.path.join(outDir, build_bids({**xfmLabels, 'extension': 'mat'}))
        itkTxt = os.path.join(outDir, build_bids({**xfmLabels, 'extension': 'txt'}))
        if progress:
            print('Running FLIRT')
        run_flirt(movingForFlirt, t1Ref, fslMat, params['flirt_params'], progress=progress)
        files['FLIRT matrix'] = fslMat

        # ---------------- 3. FLIRT -> ITK ----------------
        aff = fsl_to_itk(fslMat, movingForFlirt, t1Ref, itkTxt)
        files['ITK affine'] = itkTxt

        # ---------------- 4. resample ----------------
        #volume_labels: write each volume as its own image. Each entry is either BIDS labels for that volume,
        #e.g. {"acquisition": "mtrasym", "interpolation": "linear"}, or a string used as desc-<label>
        scaleInfo = {}   #extra sidecar fields per resampled input
        srcMap = {}      #scaled working copy -> original file, for the sidecar Sources
        volLabels = main.get('volume_labels')
        if volLabels:
            volInterp = main.get('volume_interpolation', {})
            volOut = []
            for v in volLabels:
                if isinstance(v, dict):
                    v = dict(v)
                    interp = v.pop('interpolation', params['interpolation'])
                    volOut.append((out_labels(mainOut, v), interp))
                else:
                    volOut.append((out_labels(mainOut, {}, description=v), volInterp.get(v, params['interpolation'])))
            volFiles = [os.path.join(outDir, build_bids({**lab, 'extension': 'nii.gz'})) for lab, _ in volOut]
            if len(set(volFiles)) != len(volFiles):
                raise ValueError(f"volume_labels must give each volume a different name: {volLabels}")
            factors = [None] * len(volLabels)
            pds = main.get('philips_display_scaling')
            if pds:
                fac = philips_display_factor(IN_FILE)
                if fac:
                    names = [v if isinstance(v, str) else v.get('description') or v.get('acquisition') for v in volLabels]
                    factors = [fac if (pds is True or n in pds) else None for n in names]
            split_volumes(IN_FILE, volFiles, factors)
            for f, fac in zip(volFiles, factors):
                if fac:
                    scaleInfo[f] = {'PhilipsDisplayScaling': {'Factor': fac, 'Formula': 'value x PhilipsRescaleSlope x PhilipsScaleSlope',
                                                              'Source': _source(IN_FILE.split('.nii')[0] + '.json', DATA_DIR)}}
                    if progress:
                        print(f"Philips display scaling x{fac:.6g} applied to {os.path.basename(f)}")
            mainJobs = [(f, lab, _ORDER[interp.lower()]) for f, (lab, interp) in zip(volFiles, volOut)]
            for f in volFiles:
                files[f"{os.path.basename(f)} (volume of {os.path.basename(IN_FILE)})"] = f
        else:
            mainJobs = [(IN_FILE, mainOut, order)]
            if main.get('philips_display_scaling') is True:
                fac = philips_display_factor(IN_FILE)
                if fac:
                    scaled = os.path.join(work, os.path.basename(IN_FILE))
                    _scale_image(IN_FILE, scaled, fac)
                    srcMap[scaled] = IN_FILE
                    scaleInfo[scaled] = {'PhilipsDisplayScaling': {'Factor': fac, 'Formula': 'value x PhilipsRescaleSlope x PhilipsScaleSlope',
                                                                   'Source': _source(IN_FILE.split('.nii')[0] + '.json', DATA_DIR)}}
                    mainJobs = [(scaled, mainOut, order)]
        jobs = mainJobs + [
            (f, out_labels(parse_bids(f), sp.get('output_bids_labels', {})), _ORDER[sp.get('interpolation', params['interpolation']).lower()])
            for f, sp in secondaries]
        regT1 = os.path.join(outDir, build_bids(out_labels(mainOut, {}, space='T1w', description='ref', extension='nii.gz')))
        resample(refVol, [aff], anat['t1w'], regT1, order)
        outputs = {'T1w': []}
        for f, labels, o in jobs:
            out = os.path.join(outDir, build_bids(out_labels(labels, {}, space='T1w', extension='nii.gz')))
            if progress:
                print(f"Resampling {os.path.basename(f)} -> {os.path.basename(out)}")
            resample(f, [aff], anat['t1w'], out, o)
            _write_json(out.replace('.nii.gz', '.json'), {
                **scaleInfo.get(f, {}),
                'Sources': [_source(srcMap.get(f, f), DATA_DIR), _source(anat['t1w'], DATA_DIR)],
                'SpatialReference': _source(anat['t1w'], DATA_DIR),
                'Transforms': [_source(itkTxt, DATA_DIR)],
                'RegistrationVolume': _source(refVol, DATA_DIR),
                'Interpolation': {0: 'nearest', 1: 'linear', 3: 'cubic spline'}.get(o, o),
                'FlirtParameters': params['flirt_params']})
            outputs['T1w'].append(out)
            files[f"{os.path.basename(f)} in T1w"] = out

        # FreeSurfer conformed space (aparc+aseg grid), named like connect_compute_segstats outputs
        regFS = None
        if params['freesurfer']:
            fs = find_freesurfer(DATA_DIR, params['freesurfer'].get('subjects_dir', _DEFAULTS['freesurfer']['subjects_dir']), sub, ses, anat['anat_dir'])
            if not fs:
                print(f"WARNING: no FreeSurfer mri/T1.mgz for sub-{sub}, skipping FreeSurfer-space outputs")
            else:
                if fs['xfm']:
                    fsChain = [nt.linear.load(fs['xfm'], fmt='itk'), aff]
                else:
                    print(f"WARNING: no from-T1w_to-fsnative xfm in {anat['anat_dir']}, assuming T1w and FreeSurfer share scanner coordinates")
                    fsChain = [aff]
                if progress:
                    print(f"FreeSurfer T1: {fs['t1']}")
                outputs['FST1w'] = []
                regFS = os.path.join(outDir, build_bids(out_labels(mainOut, {}, space='FST1w', description='ref', extension='nii.gz')))
                resample(refVol, fsChain, fs['t1'], regFS, order)
                for f, labels, o in jobs:
                    out = os.path.join(outDir, build_bids(out_labels(labels, {}, space='FST1w', extension='nii.gz')))
                    if progress:
                        print(f"Resampling {os.path.basename(f)} -> {os.path.basename(out)}")
                    resample(f, fsChain, fs['t1'], out, o)
                    _write_json(out.replace('.nii.gz', '.json'), {
                        **scaleInfo.get(f, {}),
                        'Sources': [_source(srcMap.get(f, f), DATA_DIR)],
                        'SpatialReference': _source(fs['t1'], DATA_DIR),
                        'Transforms': ([_source(fs['xfm'], DATA_DIR)] if fs['xfm'] else []) + [_source(itkTxt, DATA_DIR)],
                        'RegistrationVolume': _source(refVol, DATA_DIR),
                        'Interpolation': {0: 'nearest', 1: 'linear', 3: 'cubic spline'}.get(o, o)})
                    outputs['FST1w'].append(out)
                    files[f"{os.path.basename(f)} in FreeSurfer T1 space"] = out

        regStd = {}
        for sp in params['standard_params']:
            space, res = sp['space'], sp.get('resolution')
            std = anat['standard'].get(space, {})
            if not std.get('xfm'):
                print(f"WARNING: no from-T1w_to-{space}_mode-image_xfm.h5 in {anat['anat_dir']}; add {space} to fMRIPrep --output-spaces. Skipping {space}.")
                continue
            ref = std.get('ref') or _templateflow_ref(space, res)
            if not ref:
                print(f"WARNING: no {space} reference grid found, skipping {space}")
                continue
            if std['xfm'].endswith('.h5'):
                chain = list(nt.manip.load(std['xfm'], fmt='itk').transforms) + [aff]
            else:
                chain = [nt.linear.load(std['xfm'], fmt='itk'), aff]
            outputs[space] = []
            regStd[space] = (os.path.join(outDir, build_bids(out_labels(mainOut, {}, space=space, resolution=res, description='ref', extension='nii.gz'))), ref, std.get('mask'))
            resample(refVol, chain, ref, regStd[space][0], order)
            for f, labels, o in jobs:
                out = os.path.join(outDir, build_bids(out_labels(labels, {}, space=space, resolution=res, extension='nii.gz')))
                if progress:
                    print(f"Resampling {os.path.basename(f)} -> {os.path.basename(out)}")
                resample(f, chain, ref, out, o)
                _write_json(out.replace('.nii.gz', '.json'), {
                    **scaleInfo.get(f, {}),
                    'Sources': [_source(srcMap.get(f, f), DATA_DIR)],
                    'SpatialReference': _source(ref, DATA_DIR) if ref.startswith(DATA_DIR) else os.path.basename(ref),
                    'Transforms': [_source(std['xfm'], DATA_DIR), _source(itkTxt, DATA_DIR)],
                    'RegistrationVolume': _source(refVol, DATA_DIR),
                    'Interpolation': {0: 'nearest', 1: 'linear', 3: 'cubic spline'}.get(o, o)})
                outputs[space].append(out)
                files[f"{os.path.basename(f)} in {space}"] = out

        # ---------------- 5. QC ----------------
        nSlices = params['qc'].get('slices', 7)
        sections = []
        metrics = {'T1w': registration_metrics(regT1, anat['t1w'], anat['mask'])}
        if regFS:
            #FreeSurfer's skull-stripped brainmask.mgz (or aparc+aseg) as the brain, like the nipreps mask for T1w
            fsMask = next((m for m in (os.path.join(fs['subject_dir'], 'mri', 'brainmask.mgz'),
                                       os.path.join(fs['subject_dir'], 'mri', 'aparc+aseg.mgz')) if os.path.isfile(m)), None)
            metrics['FST1w'] = registration_metrics(regFS, fs['t1'], fsMask)
        if anat['dseg']:
            contour = _binary(anat['dseg'][0], os.path.join(work, 'wm.nii.gz'), labels=anat['dseg'][1])
            contourText = 'Red line: white matter boundary from the nipreps segmentation'
        else:
            contour = anat['mask']
            contourText = 'Red line: nipreps brain mask'

        png = os.path.join(figDir, build_bids(out_labels(mainOut, {}, description='coreg', extension='png')))
        qc_figure([('T1w', anat['t1w'], 'gray'), (f'{suffix} in T1w', regT1, 'gray')], contour, png,
                  f"sub-{sub} {'ses-' + ses if ses else ''}: {suffix} -> T1w (FLIRT)", nSlices, cut_extent=regT1)
        sections.append(('Registration to T1w', png, f"The same contour is drawn on the T1w (top) and the registered {suffix} (bottom) in each view; it should follow the same anatomy in both. {contourText}."))

        for f, labels, o in jobs[1:]:
            reg = os.path.join(outDir, build_bids(out_labels(labels, {}, space='T1w', extension='nii.gz')))
            png2 = os.path.join(figDir, build_bids(out_labels(labels, {}, description=f"{labels.get('description') or ''}coreg", extension='png')))
            secName = '_'.join(p for p in os.path.basename(reg).split('_') if not p.startswith(('sub-', 'ses-', 'space-')))
            qc_figure([(f"{secName.split('.')[0]} in T1w", reg, 'viridis', anat['t1w'])], contour, png2,
                      os.path.basename(reg), nSlices, cut_extent=reg)
            sections.append((f"{os.path.basename(reg).split('_space-')[0]} in T1w", png2, f"Resampled with the main image's registration. {contourText}."))

        if regFS:
            aseg = os.path.join(fs['subject_dir'], 'mri', 'aparc+aseg.mgz')
            fsContour = _binary(aseg, os.path.join(work, 'fs_wm.nii.gz'), labels=[2, 41]) if os.path.isfile(aseg) else None
            png4 = os.path.join(figDir, build_bids(out_labels(mainOut, {}, space='FST1w', description='coreg', extension='png')))
            qc_figure([('FreeSurfer T1', fs['t1'], 'gray'), (f'{suffix} in FreeSurfer T1', regFS, 'gray')], fsContour, png4,
                      f"sub-{sub} {'ses-' + ses if ses else ''}: {suffix} -> FreeSurfer T1 ({os.path.basename(fs['subject_dir'])})", nSlices, cut_extent=regFS)
            sections.append(('FreeSurfer T1 space (aparc+aseg grid)', png4, "Red line: cerebral white matter from aparc+aseg.mgz, drawn on the FreeSurfer T1 (top) and the registered image (bottom). These space-FST1w files are on the aparc+aseg grid, ready for mri_segstats."))

        for space, (reg, ref, stdMask) in regStd.items():
            metrics[space] = registration_metrics(reg, ref, stdMask)
            stdDseg = anat['standard'][space].get('dseg')
            if stdDseg:
                stdContour = _binary(stdDseg[0], os.path.join(work, f'{space}_wm.nii.gz'), labels=stdDseg[1])
                stdText = 'The red line is the white matter boundary from the nipreps segmentation in this space'
            else:
                stdContour = stdMask or _binary(ref, os.path.join(work, f'{space}_mask.nii.gz'))
                stdText = 'The red line is the brain mask in this space'
            png3 = os.path.join(figDir, build_bids(out_labels(mainOut, {}, space=space, description='norm', extension='png')))
            qc_figure([(space, ref, 'gray'), (f'{suffix} in {space}', reg, 'gray')], stdContour, png3,
                      f"sub-{sub} {'ses-' + ses if ses else ''}: {suffix} -> {space}", nSlices, cut_extent=reg)
            sections.append((f"Normalization to {space}", png3, f"{stdText}, drawn on the standard-space T1w (top) and the normalized image (bottom)."))

        qcJson = os.path.join(outDir, build_bids(out_labels(mainOut, {}, description='flirtqc', extension='json')))
        info = {'flirt.py version': VERSION, 'run at': datetime.datetime.now().isoformat(timespec='seconds'),
                'main image': IN_FILE, 'secondary images': [f for f, _ in secondaries],
                'preprocessed T1w': anat['t1w'], 'brain mask': anat['mask'],
                'standard transforms': {k: v['xfm'] for k, v in anat['standard'].items()},
                'registration volume': main.get('volume'), 'bet': main.get('bet', False),
                'flirt parameters': params['flirt_params'], 'interpolation': params['interpolation']}
        _write_json(qcJson, {'metrics': metrics, 'report': report, **info})
        files['QC metrics'] = qcJson
        title = f"FLIRT registration: {os.path.basename(IN_FILE)}"
        write_report(report, title, sections, metrics, files, info)
        print(f"SUCCESS: report written to {report}")
        return report

    finally:
        shutil.rmtree(work, ignore_errors=True)


# ******************* GROUP QC SUMMARY ********************
def qc_summary(data_dir: str, image_type: str, out_base: str=None) -> str:
    """
    Collect every ``*_desc-flirtqc_<suffix>.json`` for an image type into one TSV and one HTML page,
    sorted so the lowest T1w correlation (most likely misregistration) is first.

    :param data_dir: fullpath to the project's data directory
    :type data_dir: str

    :param image_type: output folder name used in the control file (``output_bids_location``, e.g. ``apt``)
    :type image_type: str

    :param out_base: fullpath without extension for the outputs, defaults to <data_dir>/derivatives/flirt-<image_type>_qc
    :type out_base: str, optional

    :return: fullpath to the HTML summary
    :rtype: str
    """
    import html
    import pandas as pd
    out_base = out_base or os.path.join(data_dir, 'derivatives', f"flirt-{image_type}_qc")
    rows = []
    for f in sorted(glob(os.path.join(data_dir, 'derivatives', 'sub-*', '**', image_type, '*_desc-flirtqc_*.json'), recursive=True)):
        with open(f) as j:
            d = json.load(j)
        r = {'file': os.path.basename(d['main image']), 'report': d['report']}
        for space, m in d['metrics'].items():
            for k, v in m.items():
                r[f"{space}_{k}"] = v
        rows.append(r)
    if not rows:
        print(f"No FLIRT QC files found for {image_type}")
        return None
    df = pd.DataFrame(rows)
    if 'T1w_correlation' in df:
        df = df.sort_values('T1w_correlation', na_position='first')
    df.to_csv(out_base + '.tsv', sep='\t', index=False)
    base = os.path.dirname(out_base)
    cols = [c for c in df.columns if c not in ('file', 'report')]
    body = ''
    for _, r in df.iterrows():
        body += f"<tr><td><a href=\"{html.escape(os.path.relpath(r['report'], base))}\">{html.escape(r['file'])}</a></td>" + ''.join(f"<td>{'' if pd.isna(r[c]) else r[c]}</td>" for c in cols) + '</tr>'
    with open(out_base + '.html', 'w') as fp:
        fp.write(f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>FLIRT QC: {html.escape(image_type)}</title>
<style>body{{font-family:sans-serif;margin:2em}} table{{border-collapse:collapse}} td,th{{border:1px solid #ccc;padding:4px 8px}}</style></head><body>
<h1>FLIRT QC summary: {html.escape(image_type)}</h1><p>{len(df)} images, lowest T1w correlation first. Click a file to open its report.</p>
<table><tr><th>file</th>{''.join(f'<th>{html.escape(c)}</th>' for c in cols)}</tr>{body}</table></body></html>""")
    print(f"QC summary: {out_base}.html")
    return out_base + '.html'


if __name__ == '__main__':
    """
    The entry point of this program for command-line utilization.
    """
    options = parser.parse_args()
    try:
        flirt(options.IN_FILE, options.DATA_DIR, options.CONTROL_FILE, overwrite=options.OVERWRITE, progress=options.progress)
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
