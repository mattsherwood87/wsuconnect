#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Copywrite Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 16 Dec 2026
#
# Modified on 16 Dec 2026 - data/enigma found from the installed package, not this file's location (condor copy)
VERSION = '1.0.1'
DATE = '16 December 2026'

import argparse
import os
import re
import shutil
import sys
from glob import glob


parser = argparse.ArgumentParser(description="Run the ENIGMA-DTI protocol after dtifit for one DTI session: erode the FA and register it to the ENIGMA-DTI FA template (FLIRT + FNIRT), carry FA, MD, AD and RD to the template, project them onto the ENIGMA skeleton (tbss_skeleton, FA search directions for every map), and write the mean of each map in each JHU white matter region of the skeleton. With --organize, combine the session tables of a project into group tables instead.")
parser.add_argument('-i','--in-file', action='store', dest='IN_FILE', default=None, help="fullpath to the dtifit FA image (<...>_FA.nii.gz) in derivatives/sub-<label>/ses-<label>/dwi; MD, AD and RD must be beside it")
parser.add_argument('-d','--data-dir', required=True, action='store', dest='DATA_DIR', help="fullpath to the project's data directory (project's 'dataDir' credential)")
parser.add_argument('--enigma-dir', action='store', dest='ENIGMA_DIR', default=None, help="folder with the ENIGMA-DTI template files (default: the package's data/enigma folder)")
parser.add_argument('--metrics', action='store', dest='METRICS', nargs='+', default=None, help="DTI maps to project and measure (default: FA MD AD RD); FA is always used")
parser.add_argument('--keep-work', action='store_true', dest='KEEP_WORK', default=False, help="keep the intermediate images (eroded FA, masked maps in template space)")
parser.add_argument('--organize', action='store_true', dest='ORGANIZE', default=False, help="do not process a session; combine every session table into derivatives/group_dwi/enigma_<metric>.csv and enigma_long.csv")
parser.add_argument('--participants', action='store', dest='PARTICIPANTS', default=None, help="with --organize: participants.tsv; its columns (e.g. group) are added to the tables and participants with discard=True are dropped")
parser.add_argument('--split-by', action='store', dest='SPLITBY', default=None, help="with --organize: participants.tsv column (e.g. group); also write one table per value of this column")
parser.add_argument('--overwrite', action='store_true', dest='OVERWRITE', default=False, help="overwrite existing outputs")
parser.add_argument('--progress', action='store_true', dest='progress', default=False, help="verbose mode")


# ******************* ENIGMA-DTI FILES ********************
#files of the ENIGMA-DTI package (https://enigma.ini.usc.edu/protocols/dti-protocols/) expected in data/enigma
ENIGMA_FILES = {
    'template': 'ENIGMA_DTI_FA.nii.gz',
    'mask': 'ENIGMA_DTI_FA_mask.nii.gz',
    'skeleton_mask': 'ENIGMA_DTI_FA_skeleton_mask.nii.gz',
    'skeleton_dst': 'ENIGMA_DTI_FA_skeleton_mask_dst.nii.gz',
    'jhu': 'JHU-WhiteMatter-labels-1mm.nii.gz',
    'lut': 'ENIGMA_look_up_table.txt',
}
#search rule mask used by tbss_skeleton (from $FSLDIR/data/standard unless a copy is in data/enigma)
LOWER_CINGULUM = 'LowerCingulum_1mm.nii.gz'
#FNIRT configuration used by tbss_2_reg (found by fnirt in $FSLDIR/etc/flirtsch)
FNIRT_CONFIG = 'FA_2_FMRIB58_1mm'
#tbss_skeleton threshold of the ENIGMA protocol
SKELETON_THRESHOLD = 0.049

DTI_METRICS = ['FA', 'MD', 'AD', 'RD']

#JHU white matter labels of the ENIGMA-DTI atlas (JHU-WhiteMatter-labels-1mm.nii.gz, 50 labels including IFO);
#used only when ENIGMA_look_up_table.txt is missing or cannot be read
JHU_LABELS = {
    1: 'MCP', 2: 'PCT', 3: 'GCC', 4: 'BCC', 5: 'SCC', 6: 'FX', 7: 'CST-R', 8: 'CST-L', 9: 'ML-R', 10: 'ML-L',
    11: 'ICP-R', 12: 'ICP-L', 13: 'SCP-R', 14: 'SCP-L', 15: 'CP-R', 16: 'CP-L', 17: 'ALIC-R', 18: 'ALIC-L',
    19: 'PLIC-R', 20: 'PLIC-L', 21: 'RLIC-R', 22: 'RLIC-L', 23: 'ACR-R', 24: 'ACR-L', 25: 'SCR-R', 26: 'SCR-L',
    27: 'PCR-R', 28: 'PCR-L', 29: 'PTR-R', 30: 'PTR-L', 31: 'SS-R', 32: 'SS-L', 33: 'EC-R', 34: 'EC-L',
    35: 'CGC-R', 36: 'CGC-L', 37: 'CGH-R', 38: 'CGH-L', 39: 'FX/ST-R', 40: 'FX/ST-L', 41: 'SLF-R', 42: 'SLF-L',
    43: 'SFO-R', 44: 'SFO-L', 45: 'IFO-R', 46: 'IFO-L', 47: 'UNC-R', 48: 'UNC-L', 49: 'TAP-R', 50: 'TAP-L',
}

#full JHU names -> ENIGMA abbreviations, for a look-up table that gives names instead of abbreviations
_NAME_KEYS = [
    ('middle cerebellar', 'MCP'), ('pontine', 'PCT'), ('genu', 'GCC'), ('body of corpus', 'BCC'),
    ('splenium', 'SCC'), ('stria terminalis', 'FX/ST'), ('fornix', 'FX'), ('corticospinal', 'CST'),
    ('medial lemniscus', 'ML'), ('inferior cerebellar', 'ICP'), ('superior cerebellar', 'SCP'),
    ('cerebral peduncle', 'CP'), ('anterior limb', 'ALIC'), ('posterior limb', 'PLIC'), ('retrolenticular', 'RLIC'),
    ('anterior corona', 'ACR'), ('superior corona', 'SCR'), ('posterior corona', 'PCR'),
    ('posterior thalamic', 'PTR'), ('sagittal stratum', 'SS'), ('external capsule', 'EC'),
    ('cingulate gyrus', 'CGC'), ('cingulum (cingulate', 'CGC'), ('hippocamp', 'CGH'),
    ('superior longitudinal', 'SLF'), ('superior fronto', 'SFO'), ('inferior fronto', 'IFO'),
    ('uncinate', 'UNC'), ('tapetum', 'TAP'),
]

#tracts reported by the ENIGMA protocol (averageSubjectTracts): left, right and both sides (size weighted)
_BILATERAL = ['ACR', 'ALIC', 'CGC', 'CGH', 'CST', 'EC', 'FX/ST', 'IFO', 'PCR', 'PLIC', 'PTR', 'RLIC', 'SCR',
              'SFO', 'SLF', 'SS', 'UNC']
_COMBINED = {'CC': ['GCC', 'BCC', 'SCC'], 'IC': ['ALIC', 'PLIC', 'RLIC'], 'CR': ['ACR', 'SCR', 'PCR']}
_MIDLINE = ['GCC', 'BCC', 'SCC', 'FX']
AVERAGE = 'Average'


def enigma_rois() -> dict:
    """
    The ENIGMA-DTI regions, in the order of the ENIGMA tables, as lists of JHU abbreviations.

    ``Average`` (the ENIGMA ``AverageFA``) is the whole skeleton; ``X`` is ``X-L`` and ``X-R`` together;
    CC is GCC + BCC + SCC, IC is ALIC + PLIC + RLIC and CR is ACR + SCR + PCR. Regions with more than one
    label are averaged over all their skeleton voxels, which is the size-weighted mean of the parts.

    :return: region name -> list of JHU abbreviations (``None`` for the whole skeleton)
    :rtype: dict
    """
    rois = {AVERAGE: None}
    for m in _MIDLINE:
        rois[m] = [m]
    for t in _BILATERAL:
        rois[t] = [t + '-L', t + '-R']
        rois[t + '-L'] = [t + '-L']
        rois[t + '-R'] = [t + '-R']
    for c, parts in _COMBINED.items():
        rois[c] = [p + s for p in parts for s in (('',) if c == 'CC' else ('-L', '-R'))]
        if c != 'CC':
            rois[c + '-L'] = [p + '-L' for p in parts]
            rois[c + '-R'] = [p + '-R' for p in parts]
    #ENIGMA tables are sorted by name, with AverageFA among them
    return {k: rois[k] for k in sorted(rois, key=lambda k: ('AverageFA' if k == AVERAGE else k).upper())}


def read_lut(lut_file: str=None) -> dict:
    """
    Read the JHU labels of ENIGMA_look_up_table.txt.

    Each line starts with the label number and holds either the ENIGMA abbreviation (e.g. ``ACR-L``) or the
    full JHU name with its side (e.g. ``Anterior corona radiata L``). The ENIGMA (50 label) JHU table is used
    when the file is missing or no line can be read.

    :param lut_file: fullpath to ENIGMA_look_up_table.txt, defaults to None
    :type lut_file: str, optional

    :return: label number -> abbreviation
    :rtype: dict
    """
    if not lut_file or not os.path.isfile(lut_file):
        print("WARNING: no ENIGMA look-up table, using the built-in ENIGMA JHU labels")
        return dict(JHU_LABELS)
    abbr = re.compile(r'^(MCP|PCT|GCC|BCC|SCC|FX|FX/ST|CST|ML|ICP|SCP|CP|ALIC|PLIC|RLIC|ACR|SCR|PCR|PTR|SS|EC|CGC|CGH|SLF|SFO|IFO|UNC|TAP)(-[LR])?$')
    lut = {}
    with open(lut_file, errors='replace') as fp:
        for line in fp:
            tokens = line.replace(',', '\t').split()
            if not tokens or not tokens[0].isdigit() or int(tokens[0]) == 0:
                continue
            label = int(tokens[0])
            found = next((t for t in tokens[1:] if abbr.match(t)), None)
            if not found:
                name = ' '.join(tokens[1:]).lower().replace('_', ' ')
                base = next((a for key, a in _NAME_KEYS if key in name), None)
                if base is None:
                    continue
                side = re.search(r'(?:^|[\s(-])(l|r|left|right)(?:$|[\s)])', name)
                found = base + (('-' + side.group(1)[0].upper()) if side and base not in _MIDLINE + ['MCP', 'PCT'] else '')
            lut[label] = found
    if not lut:
        print(f"WARNING: could not read {lut_file}, using the built-in ENIGMA JHU labels")
        return dict(JHU_LABELS)
    return lut


def default_enigma_dir() -> str:
    """
    The package's data/enigma folder, found from the installed wsuconnect package (not from this file, which
    HTCondor may run from a copy in its execute folder).
    """
    import wsuconnect.data
    return os.path.join(os.path.dirname(os.path.realpath(wsuconnect.data.__file__)), 'enigma')


def find_enigma_files(enigma_dir: str=None) -> dict:
    """
    Find the ENIGMA-DTI template, masks, skeleton, JHU atlas and look-up table.

    :param enigma_dir: folder with the ENIGMA-DTI files, defaults to None (the package's data/enigma)
    :type enigma_dir: str, optional

    :raises FileNotFoundError: a required file is missing

    :return: key -> fullpath (keys of ``ENIGMA_FILES`` plus ``lower_cingulum``)
    :rtype: dict
    """
    if not enigma_dir:
        enigma_dir = default_enigma_dir()
    files = {k: os.path.join(enigma_dir, v) for k, v in ENIGMA_FILES.items()}
    missing = [v for k, v in files.items() if k != 'lut' and not os.path.isfile(v)]
    lc = os.path.join(enigma_dir, LOWER_CINGULUM)
    if not os.path.isfile(lc):
        lc = os.path.join(os.environ.get('FSLDIR', '/usr/local/fsl'), 'data', 'standard', LOWER_CINGULUM)
    if not os.path.isfile(lc):
        missing.append(LOWER_CINGULUM + ' (data/enigma or $FSLDIR/data/standard)')
    if missing:
        raise FileNotFoundError("ENIGMA-DTI files not found:\n\t" + '\n\t'.join(missing))
    files['lower_cingulum'] = lc
    return files


# ******************* HELPERS ********************
def _out_names(fa_file: str) -> dict:
    """BIDS names of the session outputs, built from the dtifit FA name."""
    from wsuconnect.support_tools.flirt import parse_bids, build_bids
    labels = parse_bids(fa_file)
    keep = {k: v for k, v in labels.items() if k in ('subject', 'session', 'acquisition', 'direction', 'run', 'process')}
    d = os.path.dirname(os.path.abspath(fa_file))
    def name(**kw):
        return os.path.join(d, build_bids({**keep, **kw}))
    return {
        'dir': d,
        'stem': build_bids(keep),
        'affine': name(**{'from': 'dwi', 'to': 'ENIGMA', 'mode': 'image', 'description': 'affine', 'suffix': 'xfm', 'extension': 'mat'}),
        'warp': name(**{'from': 'dwi', 'to': 'ENIGMA', 'mode': 'image', 'suffix': 'xfm', 'extension': 'nii.gz'}),
        'fa_template': name(space='ENIGMA', suffix='FA', extension='nii.gz'),
        'skeleton': lambda m: name(space='ENIGMA', description='skeleton', suffix=m, extension='nii.gz'),
        'table': name(space='ENIGMA', description='JHU', suffix='roistats', extension='tsv'),
        'qc': os.path.join(d, 'figures', build_bids({**keep, 'space': 'ENIGMA', 'description': 'skeleton', 'suffix': 'FA', 'extension': 'png'})),
    }


def roi_table(skeletons: dict, skeleton_mask: str, jhu_file: str, lut: dict):
    """
    Mean of each skeletonized map in each ENIGMA region (see :func:`enigma_rois`), like the ENIGMA
    singleSubjROI_exe and averageSubjectTracts_exe programs.

    :param skeletons: metric -> fullpath to the map projected onto the ENIGMA skeleton
    :type skeletons: dict

    :param skeleton_mask: fullpath to ENIGMA_DTI_FA_skeleton_mask.nii.gz
    :type skeleton_mask: str

    :param jhu_file: fullpath to JHU-WhiteMatter-labels-1mm.nii.gz
    :type jhu_file: str

    :param lut: label number -> abbreviation, from :func:`read_lut`
    :type lut: dict

    :return: one row per region: roi, n_voxels and one column per metric
    :rtype: pandas.DataFrame
    """
    import nibabel as nib
    import numpy as np
    import pandas as pd

    skel = np.asanyarray(nib.load(skeleton_mask).dataobj) > 0
    jhu = np.rint(np.asanyarray(nib.load(jhu_file).dataobj)).astype(int)
    if jhu.shape != skel.shape:
        raise ValueError(f"JHU atlas {jhu.shape} and ENIGMA skeleton {skel.shape} are not on the same grid")
    data = {}
    for m, f in skeletons.items():
        d = np.asanyarray(nib.load(f).dataobj, dtype=np.float64)
        if d.shape != skel.shape:
            raise ValueError(f"{f} {d.shape} is not on the ENIGMA skeleton grid {skel.shape}")
        data[m] = d
    byAbbr = {}
    for label, a in lut.items():
        byAbbr.setdefault(a, []).append(label)

    rows = []
    for roi, parts in enigma_rois().items():
        if parts is None:
            vox = skel
        else:
            labels = [l for p in parts for l in byAbbr.get(p, [])]
            if not labels:
                rows.append({'roi': roi, 'n_voxels': 0, **{m: np.nan for m in data}})
                continue
            vox = skel & np.isin(jhu, labels)
        n = int(vox.sum())
        rows.append({'roi': roi, 'n_voxels': n, **{m: (float(d[vox].mean()) if n else np.nan) for m, d in data.items()}})
    df = pd.DataFrame(rows)
    missing = df.loc[df['n_voxels'] == 0, 'roi'].tolist()
    if missing:
        print(f"WARNING: no skeleton voxels (or no JHU label) for: {', '.join(missing)}")
    return df


def qc_skeleton(fa_template: str, fa_skeleton: str, out_file: str, title: str) -> str:
    """PNG of the subject's FA in ENIGMA space with its skeleton values on top (axial and coronal slices)."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from nilearn import plotting
    os.makedirs(os.path.dirname(out_file), exist_ok=True)
    fig, axes = plt.subplots(2, 1, figsize=(16, 5.5), facecolor='k')
    for ax, mode, cuts in ((axes[0], 'z', [-20, -10, 0, 10, 20, 30, 40, 50]), (axes[1], 'y', [-60, -40, -20, -5, 5, 20])):
        disp = plotting.plot_anat(fa_template, display_mode=mode, cut_coords=cuts, axes=ax, black_bg=True,
                                  annotate=False, draw_cross=False, dim=0, vmin=0, vmax=1)
        disp.add_overlay(fa_skeleton, cmap='autumn', vmin=0.2, vmax=0.8, threshold=1e-6)
    fig.suptitle(title, color='w', fontsize=12)
    tmp = out_file.replace('.png', f'_tmp{os.getpid()}.png')
    fig.savefig(tmp, dpi=80, facecolor='k', bbox_inches='tight')
    plt.close(fig)
    os.replace(tmp, out_file)
    return out_file


def _write_tsv(df, out_file: str):
    tmp = out_file.replace('.tsv', f'_tmp{os.getpid()}.tsv')
    df.to_csv(tmp, sep='\t', index=False, na_rep='n/a', float_format='%.6g')
    os.replace(tmp, out_file)


# ******************* MAIN FUNCTION ********************
def enigma_roi(IN_FILE: str, DATA_DIR: str=None, enigma_dir: str=None, metrics: list=None, keep_work: bool=False, overwrite: bool=False, progress: bool=False) -> str:
    """
    Run the ENIGMA-DTI TBSS protocol and ROI extraction for one dtifit session.

    Steps (ENIGMA-DTI protocol, with the FSL TBSS tools):

    1. erode the FA and zero its end slices (``tbss_1_preproc``) and make the FA mask
    2. register the eroded FA to ``ENIGMA_DTI_FA`` with FLIRT (12 dof) and FNIRT ``--config=FA_2_FMRIB58_1mm``
       (``tbss_2_reg``)
    3. mask MD, AD and RD with the FA mask, and warp FA, MD, AD and RD to the template (``applywarp``),
       masked with ``ENIGMA_DTI_FA_mask``
    4. project each map onto the ENIGMA skeleton (``tbss_skeleton -p 0.049`` with
       ``ENIGMA_DTI_FA_skeleton_mask_dst``, ``LowerCingulum_1mm`` and ``-s ENIGMA_DTI_FA_skeleton_mask``);
       MD, AD and RD use the FA search directions (``-a``)
    5. average each skeletonized map in each JHU region (:func:`roi_table`)

    Outputs, next to the dtifit maps in derivatives/sub-<label>/ses-<label>/dwi:

    * ``<...>_from-dwi_to-ENIGMA_mode-image_xfm.nii.gz`` (FNIRT warp) and ``<...>_desc-affine_xfm.mat``
    * ``<...>_space-ENIGMA_FA.nii.gz`` (FA in template space, masked)
    * ``<...>_space-ENIGMA_desc-skeleton_<metric>.nii.gz`` for each metric
    * ``<...>_space-ENIGMA_desc-JHU_roistats.tsv``: one row per ENIGMA region; roi, n_voxels and one column per metric
    * ``figures/<...>_space-ENIGMA_desc-skeleton_FA.png`` for QC

    Intermediate images go in a work folder beside the outputs (never local scratch) and are removed
    unless ``keep_work`` is set.

    :param IN_FILE: fullpath to the dtifit FA image; the other maps (``_MD``, ``_AD``, ``_RD``) must be beside it
    :type IN_FILE: str

    :param DATA_DIR: fullpath to the project's data directory, defaults to None (only used for messages)
    :type DATA_DIR: str, optional

    :param enigma_dir: folder with the ENIGMA-DTI files, defaults to None (the package's data/enigma)
    :type enigma_dir: str, optional

    :param metrics: maps to measure, defaults to None (FA, MD, AD, RD)
    :type metrics: list, optional

    :param keep_work: keep the intermediate images, defaults to False
    :type keep_work: bool, optional

    :param overwrite: redo a session that already has a table, defaults to False
    :type overwrite: bool, optional

    :param progress: verbose mode, defaults to False
    :type progress: bool, optional

    :return: fullpath to the ROI table, or None if the session was skipped
    :rtype: str
    """
    import nibabel as nib
    from wsuconnect.support_tools.flirt import _run

    if progress:
        print(f"enigma_roi.py version {VERSION} dated {DATE}")
    if not IN_FILE.endswith('_FA.nii.gz'):
        raise ValueError(f"expected a dtifit FA image (<...>_FA.nii.gz): {IN_FILE}")
    metrics = list(dict.fromkeys(['FA'] + [m for m in (metrics or DTI_METRICS) if m != 'FA']))
    files = find_enigma_files(enigma_dir)
    out = _out_names(IN_FILE)
    if os.path.isfile(out['table']) and not overwrite:
        print(f"ROI table already exists, skipping (use --overwrite to redo): {out['table']}")
        return None

    base = IN_FILE[:-len('_FA.nii.gz')]
    inputs = {'FA': IN_FILE}
    for m in metrics[1:]:
        f = f"{base}_{m}.nii.gz"
        if not os.path.isfile(f) and m in ('AD', 'RD') and os.path.isfile(base + '_L1.nii.gz'):
            from wsuconnect.support_tools.dti_flirt import compute_dti_metrics
            compute_dti_metrics(base + '_L1.nii.gz', progress=progress)
        if os.path.isfile(f):
            inputs[m] = f
        else:
            print(f"WARNING: {f} not found, {m} is left out")

    work = os.path.join(out['dir'], f"enigma_work_{out['stem']}")
    if os.path.isdir(work):
        shutil.rmtree(work)
    os.makedirs(work)
    w = lambda name: os.path.join(work, name)

    try:
        # 1. tbss_1_preproc: erode the FA and zero the end slices
        dims = nib.load(IN_FILE).shape[:3]
        faEro = w('FA_eroded.nii.gz')
        _run(['fslmaths', IN_FILE, '-min', 1, '-ero', '-roi', 1, dims[0] - 2, 1, dims[1] - 2, 1, dims[2] - 2, 0, 1, faEro], progress)
        faMask = w('FA_mask.nii.gz')
        _run(['fslmaths', faEro, '-bin', faMask, '-odt', 'char'], progress)

        # 2. tbss_2_reg: FA -> ENIGMA FA template
        _run(['flirt', '-in', faEro, '-ref', files['template'], '-omat', out['affine'], '-dof', 12], progress)
        _run(['fnirt', f"--in={faEro}", f"--ref={files['template']}", f"--aff={out['affine']}",
              f"--cout={out['warp']}", f"--config={FNIRT_CONFIG}", f"--logout={w('fnirt.log')}"], progress)

        # 3. masked maps to the template
        inTarget = {}
        for m, f in inputs.items():
            src = faEro
            if m != 'FA':
                src = w(f"{m}_masked.nii.gz")
                _run(['fslmaths', f, '-mas', faMask, src], progress)
            warped = w(f"{m}_to_target.nii.gz")
            _run(['applywarp', '-i', src, '-o', warped, '-r', files['template'], '-w', out['warp']], progress)
            final = out['fa_template'] if m == 'FA' else w(f"{m}_masked_to_target.nii.gz")
            _run(['fslmaths', warped, '-mas', files['mask'], final], progress)
            inTarget[m] = final

        # 4. skeleton projection (FA search directions for every map)
        skeletons = {}
        for m, f in inTarget.items():
            cmd = ['tbss_skeleton', '-i', files['template'], '-p', SKELETON_THRESHOLD, files['skeleton_dst'],
                   files['lower_cingulum'], inTarget['FA'], out['skeleton'](m)]
            if m != 'FA':
                cmd += ['-a', f]
            cmd += ['-s', files['skeleton_mask']]
            _run(cmd, progress)
            skeletons[m] = out['skeleton'](m)

        # 5. ROI means
        df = roi_table(skeletons, files['skeleton_mask'], files['jhu'], read_lut(files['lut']))
        _write_tsv(df, out['table'])
        print(f"SUCCESS: wrote {out['table']}")

        try:
            qc_skeleton(out['fa_template'], skeletons['FA'], out['qc'], f"{out['stem']}: FA in ENIGMA space, skeleton FA")
        except Exception as e:
            print(f"WARNING: QC figure not written: {e}")
    finally:
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)

    return out['table']


# ******************* GROUP TABLES ********************
def organize_enigma(data_dir: str, out_dir: str=None, participants_tsv: str=None, split_by: str=None) -> list:
    """
    Combine the session ROI tables (``*_space-ENIGMA_desc-JHU_roistats.tsv``) of a project into group tables.

    Writes to ``out_dir`` (default derivatives/group_dwi):

    * ``enigma_long.csv``: one row per session and region, with n_voxels and every metric
    * ``enigma_<metric>.csv`` for each metric: one row per participant and session (and acquisition, direction
      or run when they vary), one column per ENIGMA region, with the participants.tsv columns in front
    * ``enigma_<metric>_<split_by>-<value>.csv`` for each value of ``split_by``

    :param data_dir: fullpath to the project's data directory
    :type data_dir: str

    :param out_dir: output folder, defaults to None (derivatives/group_dwi)
    :type out_dir: str, optional

    :param participants_tsv: participants.tsv, defaults to None
    :type participants_tsv: str, optional

    :param split_by: participants.tsv column to also write one table per value of, defaults to None
    :type split_by: str, optional

    :return: fullpaths of the written tables
    :rtype: list
    """
    import pandas as pd
    from wsuconnect.support_tools.flirt import parse_bids
    from wsuconnect.support_tools.organize_segstats import read_participants, _write_csv, _safe

    out_dir = out_dir or os.path.join(data_dir, 'derivatives', 'group_dwi')
    tables = sorted(set(glob(os.path.join(data_dir, 'derivatives', 'sub-*', 'dwi', '*_space-ENIGMA_desc-JHU_roistats.tsv'))
                        + glob(os.path.join(data_dir, 'derivatives', 'sub-*', 'ses-*', 'dwi', '*_space-ENIGMA_desc-JHU_roistats.tsv'))))
    tables = [t for t in tables if '_tmp' not in os.path.basename(t)]
    if not tables:
        print(f"WARNING: no ENIGMA ROI tables found in {os.path.join(data_dir, 'derivatives')}")
        return []
    print(f"found {len(tables)} ENIGMA ROI tables")

    entityCols = [('acquisition', 'acq'), ('direction', 'dir'), ('run', 'run'), ('process', 'proc')]
    ls = []
    for t in tables:
        labels = parse_bids(t)
        df = pd.read_csv(t, sep='\t', na_values='n/a')
        df.insert(0, 'participant_id', 'sub-' + labels['subject'])
        df.insert(1, 'session', 'ses-' + labels['session'] if labels.get('session') else None)
        for i, (k, col) in enumerate(entityCols):
            df.insert(2 + i, col, labels.get(k))
        df['file'] = os.path.basename(t)
        ls.append(df)
    df_long = pd.concat(ls, ignore_index=True)

    df_participants = read_participants(participants_tsv) if participants_tsv else None
    if df_participants is not None:
        keep = df_long['participant_id'].isin(df_participants['participant_id'])
        dropped = sorted(df_long.loc[~keep, 'participant_id'].unique())
        if dropped:
            print(f"dropping participants not in participants.tsv or set to discard: {', '.join(dropped)}")
        df_long = df_long[keep]

    os.makedirs(out_dir, exist_ok=True)
    written = []
    idCols = ['participant_id', 'session'] + [c for _, c in entityCols]
    #index on the entities that vary (or are present)
    index = [c for c in idCols if df_long[c].notna().any() and (c in ('participant_id', 'session') or df_long[c].nunique() > 1)]
    metrics = [c for c in df_long.columns if c not in idCols + ['roi', 'n_voxels', 'file']]
    longFile = os.path.join(out_dir, 'enigma_long.csv')
    _write_csv(df_long[index + ['roi', 'n_voxels'] + metrics + ['file']], longFile)
    written.append(longFile)

    roiOrder = list(enigma_rois())
    df_long = df_long.copy()
    df_long[index] = df_long[index].fillna('n/a')
    for m in metrics:
        wide = df_long.pivot_table(index=index, columns='roi', values=m, aggfunc='first', sort=True, dropna=False)
        wide = wide[[r for r in roiOrder if r in wide.columns]].reset_index()
        wide.columns.name = None
        if df_participants is not None:
            wide = df_participants.merge(wide, on='participant_id', how='right')
            front = list(dict.fromkeys(c for c in [split_by, 'group'] if c and c in wide.columns))
            wide = wide[front + [c for c in wide.columns if c not in front]]
        outFile = os.path.join(out_dir, f"enigma_{_safe(m)}.csv")
        _write_csv(wide, outFile)
        written.append(outFile)
        if split_by:
            if split_by not in wide.columns:
                print(f"WARNING: column {split_by} not in participants.tsv, not splitting")
                continue
            for value, df_g in wide.groupby(split_by, dropna=False):
                gFile = os.path.join(out_dir, f"enigma_{_safe(m)}_{_safe(split_by)}-{_safe(value)}.csv")
                _write_csv(df_g, gFile)
                written.append(gFile)
    return written


if __name__ == '__main__':
    """
    The entry point of this program for command-line utilization.
    """
    options = parser.parse_args()
    try:
        if options.ORGANIZE:
            if not organize_enigma(options.DATA_DIR, participants_tsv=options.PARTICIPANTS, split_by=options.SPLITBY):
                sys.exit(1)
        elif options.IN_FILE:
            enigma_roi(options.IN_FILE, options.DATA_DIR, enigma_dir=options.ENIGMA_DIR, metrics=options.METRICS,
                       keep_work=options.KEEP_WORK, overwrite=options.OVERWRITE, progress=options.progress)
        else:
            parser.error('give --in-file (one session) or --organize (group tables)')
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
