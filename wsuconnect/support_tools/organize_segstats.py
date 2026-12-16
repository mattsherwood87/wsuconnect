#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Copywrite Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 16 Dec 2026
#
# Modified on
VERSION = '1.0.0'
DATE = '16 December 2026'

import argparse
import os
import re
import sys
from glob import glob

import pandas as pd

#input argument parser
parser = argparse.ArgumentParser(description="Combine mri_segstats summary (.dat) files from every participant and session into group tables: one long table, plus one wide table (one row per participant/session, one column per region) for each metric and statistic.")
parser.add_argument('-g','--dat-glob', required=True, action='append', dest="DATGLOB", help="glob pattern of the .dat files to combine; repeat for more patterns (e.g. one per metric)", default=None)
parser.add_argument('-o','--out-dir', required=True, action='store', dest="OUTDIR", help="output directory for the tables", default=None)
parser.add_argument('--prefix', action='store', dest="PREFIX", help="prefix of the output file names (default: segstats)", default='segstats')
parser.add_argument('--participants', action='store', dest="PARTICIPANTS", help="participants.tsv; its columns (e.g. group) are added to the tables and participants with discard=True are dropped", default=None)
parser.add_argument('--stat', action='append', dest="STAT", help="mri_segstats column(s) to put in the wide tables (default: Mean); repeat for more, e.g. --stat Mean --stat StdDev", default=None)
parser.add_argument('--include', action='store', dest="INCLUDE", help="only keep regions whose name matches this regular expression (e.g. 'ctx' for cortical regions)", default=None)
parser.add_argument('--exclude', action='store', dest="EXCLUDE", help="drop regions whose name matches this regular expression (e.g. 'Unknown|Ventricle')", default=None)
parser.add_argument('--include-for', nargs=2, action='append', metavar=('SEG','REGEX'), dest="INCLUDEFOR", help="like --include, for one segmentation only, e.g. --include-for wmparc wm- --include-for aparc+aseg ctx; repeat for more", default=None)
parser.add_argument('--exclude-for', nargs=2, action='append', metavar=('SEG','REGEX'), dest="EXCLUDEFOR", help="like --exclude, for one segmentation only; repeat for more", default=None)
parser.add_argument('--split-by', action='store', dest="SPLITBY", help="participants.tsv column (e.g. group); also write one wide table per value of this column", default=None)


DEFAULT_SEG = 'aparc+aseg'
DEFAULT_COLUMNS = ['Index','SegId','NVoxels','Volume_mm3','StructName','Mean','StdDev','Min','Max','Range']
SKIP_ENTITIES = ['sub','ses','space']
INTENSITY_COLUMNS = ['Mean','StdDev','Min','Max','Range']


def segstats_patterns(entry: dict) -> list:
    """
    Expand one entry of <project>_compute_segstats_input.json into one search pattern per metric.

    The last element of ``regex`` may hold ``{metric}``; it is replaced with each name in the
    optional ``metrics`` list, e.g. ``"*_space-T1w_{metric}.nii.gz"`` with
    ``"metrics": ["FA","MD","AD","RD"]``. Without ``metrics`` the entry gives a single pattern.

    :param entry: one input type from the compute_segstats input JSON (has ``regex`` and ``type``)
    :type entry: dict

    :return: list of (metric, regex list) pairs; metric is None when ``metrics`` is not given
    :rtype: list
    """
    regex = list(entry['regex'])
    metrics = entry.get('metrics')
    if not metrics:
        if '{metric}' in regex[-1]:
            raise ValueError(f"regex {regex[-1]} has {{metric}} but the entry has no metrics list")
        return [(None, regex)]
    if '{metric}' not in regex[-1]:
        raise ValueError(f"the entry lists metrics but the last regex element has no {{metric}}: {regex[-1]}")
    return [(m, regex[:-1] + [regex[-1].replace('{metric}', m)]) for m in metrics]


def dat_name_pattern(in_pattern: str, seg: str = DEFAULT_SEG) -> str:
    """
    Turn a search pattern for compute_segstats input files into the pattern of the .dat files it
    writes (``space-<label>`` becomes ``space-FS<label>``, ``.nii.gz`` becomes ``_<seg>.dat``).

    :param in_pattern: file name glob of the input images, e.g. ``*_space-T1w_FA.nii.gz``
    :type in_pattern: str

    :param seg: FreeSurfer segmentation name, e.g. ``aparc+aseg`` or ``wmparc``, defaults to 'aparc+aseg'
    :type seg: str, optional

    :return: file name glob of the .dat files, e.g. ``*_space-FST1w_FA_aparc+aseg.dat``
    :rtype: str
    """
    pattern = in_pattern.replace('space-', 'space-FS')
    if pattern.endswith('.nii.gz'):
        pattern = pattern[:-len('.nii.gz')]
    elif pattern.endswith('.nii'):
        pattern = pattern[:-len('.nii')]
    return pattern + f'_{seg}.dat'


def segstats_dat_globs(data_dir: str, entry: dict) -> list:
    """
    Glob patterns of the .dat files that connect_compute_segstats.py writes for one entry of
    <project>_compute_segstats_input.json (one pattern per metric). The entry's optional ``seg``
    (default ``aparc+aseg``, or e.g. ``wmparc``) names the segmentation.

    :param data_dir: project directory (holds derivatives/)
    :type data_dir: str

    :param entry: one input type from the compute_segstats input JSON
    :type entry: dict

    :return: glob patterns, e.g. ``<data_dir>/derivatives/sub-*/ses-*/dwi/*_space-FST1w_FA_aparc+aseg.dat``
    :rtype: list
    """
    return [os.path.join(data_dir, 'derivatives', 'sub-*', 'ses-*', entry['type'], dat_name_pattern(regex[-1], seg))
            for seg in segstats_segs(entry) for _, regex in segstats_patterns(entry)]


def segstats_segs(entry: dict) -> list:
    """
    Read the optional ``seg`` of one compute_segstats input JSON entry: one FreeSurfer
    segmentation name or a list, e.g. ``"seg": ["aparc+aseg", "wmparc"]`` for cortical (gray
    matter) and white-matter regions from one run. Defaults to ``["aparc+aseg"]``.

    :return: segmentation names
    :rtype: list
    """
    seg = entry.get('seg') or DEFAULT_SEG
    return [seg] if isinstance(seg, str) else list(seg)


def segstats_multiplier(entry: dict, metric: str = None) -> float:
    """
    Read the optional ``mul`` of one compute_segstats input JSON entry: one number for every
    metric, or one per metric, e.g. ``"mul": {"MD": 1000, "AD": 1000, "RD": 1000}``.
    mri_segstats writes 4 decimals, so diffusivities around 0.0008 mm2/s need ``1000`` to keep
    their precision; the organizer divides it back out.

    :param entry: one input type from the compute_segstats input JSON
    :type entry: dict

    :param metric: metric name from ``metrics``, defaults to None
    :type metric: str, optional

    :return: the multiplier, or None when not set
    :rtype: float
    """
    mul = entry.get('mul')
    if isinstance(mul, dict):
        mul = mul.get(metric) if metric else None
    return float(mul) if mul else None


def organize_options(entry: dict) -> dict:
    """
    Read the optional ``organize`` block of one compute_segstats input JSON entry, e.g.
    ``"organize": {"stat": ["Mean"], "include": "ctx", "exclude": null, "split_by": "group"}``.
    ``include`` and ``exclude`` may also give one regular expression per segmentation, e.g.
    ``"include": {"aparc+aseg": "ctx", "wmparc": "wm-"}``.

    :return: keyword arguments for :func:`organize_segstats`
    :rtype: dict
    """
    org = entry.get('organize') or {}
    stats = org.get('stat', ['Mean'])
    if isinstance(stats, str):
        stats = [stats]
    return {'stats': stats, 'include': org.get('include'), 'exclude': org.get('exclude'), 'split_by': org.get('split_by')}


def read_segstats_dat(dat_file: str) -> pd.DataFrame:
    """
    Read an mri_segstats summary file. Column names come from its ``# ColHeaders`` line. When
    mri_segstats ran with ``--mul`` (or ``--div``), as recorded on its ``# cmdline`` line, the
    intensity columns (Mean, StdDev, Min, Max, Range) are divided back to the image's own units,
    which keeps the precision of small values such as MD/AD/RD (mri_segstats writes 4 decimals).

    :param dat_file: fullpath to the .dat file
    :type dat_file: str

    :return: one row per region
    :rtype: pandas.DataFrame
    """
    columns = None
    rows = []
    scale = 1.0
    with open(dat_file) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if line.startswith('#'):
                if line.startswith('# ColHeaders'):
                    columns = line.split()[2:]
                elif line.startswith('# cmdline'):
                    parts = line.split()
                    if '--mul' in parts:
                        scale *= float(parts[parts.index('--mul') + 1])
                    if '--div' in parts:
                        scale /= float(parts[parts.index('--div') + 1])
                continue
            rows.append(line.split())
    if columns is None:
        columns = DEFAULT_COLUMNS
    if rows and len(rows[0]) != len(columns):
        columns = (columns + DEFAULT_COLUMNS[len(columns):])[:len(rows[0])]
    df = pd.DataFrame(rows, columns=columns)
    for c in df.columns:
        if c != 'StructName':
            df[c] = pd.to_numeric(df[c], errors='coerce')
    if scale != 1.0:
        for c in INTENSITY_COLUMNS:
            if c in df.columns:
                df[c] = df[c] / scale
    return df


def file_entities(dat_file: str) -> dict:
    """
    Read the BIDS entities and suffix from a segstats .dat file name.

    :param dat_file: fullpath or name of the .dat file
    :type dat_file: str

    :return: entities, suffix and segmentation (e.g. ``{'sub': '01', 'ses': '1', 'acq': 'axial', 'suffix': 'FA', 'seg': 'wmparc'}``)
    :rtype: dict
    """
    name = os.path.basename(dat_file)
    if name.endswith('.dat'):
        name = name[:-len('.dat')]
    parts = name.split('_')
    #compute_segstats names files <input name>_<segmentation>.dat; segmentation names have no '_' or '-'
    seg = None
    if len(parts) > 1 and '-' not in parts[-1]:
        seg = parts.pop()
    labels = {}
    for p in parts[:-1]:
        if '-' in p:
            k, v = p.split('-', 1)
            labels[k] = v
    last = parts[-1]
    if '-' in last:
        k, v = last.split('-', 1)
        labels[k] = v
        labels['suffix'] = None
    else:
        labels['suffix'] = last
    labels['seg'] = seg
    return labels


def read_participants(participants_tsv: str) -> pd.DataFrame:
    """
    Read participants.tsv, drop rows with discard=True and make participant_id start with ``sub-``.
    """
    df = pd.read_csv(participants_tsv, sep='\t', dtype={'participant_id': str})
    if 'discard' in df.columns:
        discard = df['discard'].astype(str).str.strip().str.lower().isin(['true','1','yes'])
        df = df[~discard].drop(columns='discard')
    df['participant_id'] = df['participant_id'].apply(lambda x: x if str(x).startswith('sub-') else 'sub-' + str(x))
    return df


def _write_csv(df: pd.DataFrame, out_file: str):
    #write to a temporary name first so a partly written table is never read
    tmp = out_file.replace('.csv', f'_tmp{os.getpid()}.csv')
    df.to_csv(tmp, index=False)
    os.replace(tmp, out_file)
    print(f"SUCCESS: wrote {out_file}")


def _named_seg(seg) -> bool:
    #the segmentation goes in output file names unless it is the default aparc+aseg
    return bool(seg) and str(seg) != 'nan' and seg != DEFAULT_SEG


def _region_match(df: pd.DataFrame, spec, default: bool) -> pd.Series:
    #regions matching spec: one regular expression, or a dict of one per segmentation
    #(rows of a segmentation missing from the dict get default)
    if isinstance(spec, str):
        return df['StructName'].str.contains(spec, regex=True, na=False)
    match = pd.Series(default, index=df.index)
    for seg, regex in spec.items():
        rows = df['seg'] == seg
        if regex:
            match[rows] = df.loc[rows, 'StructName'].str.contains(regex, regex=True, na=False)
    return match


def _safe(s) -> str:
    return re.sub(r'[^A-Za-z0-9-]', '', str(s))


# *******************  MAIN  ********************
def organize_segstats(dat_globs: list, out_dir: str, prefix: str = 'segstats', participants_tsv: str = None, stats: list = None, include: str | dict = None, exclude: str | dict = None, split_by: str = None) -> list:
    """
    Combine mri_segstats summary (.dat) files from every participant and session into group tables.

    Writes to ``out_dir``:

    * ``<prefix>_long.csv``: one row per file and region, with every mri_segstats column
      (``<prefix>_<seg>_long.csv`` for a segmentation other than aparc+aseg)
    * ``<prefix>_<metric>_<stat>.csv`` for each metric (BIDS suffix of the .dat file, e.g. FA, MD,
      cbf) and statistic (``<prefix>_<metric>_<seg>_<stat>.csv`` for a segmentation other than
      aparc+aseg, e.g. ``dti_FA_wmparc_Mean.csv``): one row per participant, session and any other entity that varies
      (run, acq, task, desc ...), one column per region, with the participants.tsv columns in front
    * ``<prefix>_<metric>_<stat>_<split_by>-<value>.csv`` for each value of ``split_by``

    :param dat_globs: glob pattern(s) of the .dat files to combine
    :type dat_globs: list

    :param out_dir: output directory for the tables
    :type out_dir: str

    :param prefix: prefix of the output file names, defaults to 'segstats'
    :type prefix: str, optional

    :param participants_tsv: fullpath to participants.tsv, defaults to None
    :type participants_tsv: str, optional

    :param stats: mri_segstats columns for the wide tables, defaults to ['Mean']
    :type stats: list, optional

    :param include: keep only regions matching this regular expression, or a dict of one regular
        expression per segmentation (e.g. ``{'aparc+aseg': 'ctx', 'wmparc': 'wm-'}``), defaults to None
    :type include: str | dict, optional

    :param exclude: drop regions matching this regular expression (or a dict per segmentation), defaults to None
    :type exclude: str | dict, optional

    :param split_by: participants.tsv column to also write one table per value of, defaults to None
    :type split_by: str, optional

    :return: fullpaths of the written tables
    :rtype: list
    """
    if isinstance(dat_globs, str):
        dat_globs = [dat_globs]
    stats = stats or ['Mean']

    datFiles = sorted(set(f for g in dat_globs for f in glob(g) if '_tmp' not in os.path.basename(f)))
    if not datFiles:
        print(f"WARNING: no .dat files found for {dat_globs}")
        return []
    print(f"found {len(datFiles)} .dat files")

    df_participants = read_participants(participants_tsv) if participants_tsv else None

    ls_df = []
    entityOrder = []
    for f in datFiles:
        labels = file_entities(f)
        if 'sub' not in labels:
            print(f"WARNING: no sub- entity, skipping {f}")
            continue
        df = read_segstats_dat(f)
        if df.empty:
            print(f"WARNING: no regions in {f}")
            continue
        for k in labels:
            if k not in SKIP_ENTITIES + ['suffix', 'seg'] and k not in entityOrder:
                entityOrder.append(k)
        df.insert(0, 'participant_id', 'sub-' + labels['sub'])
        df.insert(1, 'session', 'ses-' + labels['ses'] if 'ses' in labels else None)
        for i, k in enumerate([k for k in labels if k not in SKIP_ENTITIES + ['suffix', 'seg']]):
            df.insert(2 + i, k, labels[k])
        df.insert(2, 'metric', labels['suffix'])
        df.insert(3, 'seg', labels['seg'])
        df['file'] = os.path.basename(f)
        ls_df.append(df)

    if not ls_df:
        print("WARNING: no usable .dat files")
        return []
    df_long = pd.concat(ls_df, ignore_index=True)

    if include:
        df_long = df_long[_region_match(df_long, include, True)]
    if exclude:
        df_long = df_long[~_region_match(df_long, exclude, False)]

    if df_participants is not None:
        keep = df_long['participant_id'].isin(df_participants['participant_id'])
        dropped = sorted(df_long.loc[~keep, 'participant_id'].unique())
        if dropped:
            print(f"dropping participants not in participants.tsv or set to discard: {', '.join(dropped)}")
        df_long = df_long[keep]

    os.makedirs(out_dir, exist_ok=True)
    written = []

    idCols = ['participant_id', 'session'] + [k for k in entityOrder if k in df_long.columns]
    longCols = idCols + ['metric', 'seg'] + [c for c in df_long.columns if c not in idCols + ['metric', 'seg']]
    for seg, df_seg in df_long.groupby('seg', sort=False, dropna=False):
        longFile = os.path.join(out_dir, prefix + (f'_{_safe(seg)}' if _named_seg(seg) else '') + '_long.csv')
        _write_csv(df_seg[longCols], longFile)
        written.append(longFile)

    #keep the region columns in segmentation order
    regionOrder = df_long.sort_values('SegId' if 'SegId' in df_long.columns else 'StructName')['StructName'].drop_duplicates().tolist()

    #one set of wide tables per segmentation and metric
    for (seg, metric), df_metric in df_long.groupby(['seg', 'metric'], sort=False, dropna=False):
        #index on the entities that are present for this metric
        index = [c for c in idCols if df_metric[c].notna().any()]
        df_metric = df_metric.copy()
        df_metric[index] = df_metric[index].fillna('n/a')
        dup = df_metric.duplicated(subset=index + ['StructName'], keep=False)
        if dup.any():
            print(f"WARNING: more than one file for the same participant/session/region in metric {metric} ({seg}); keeping the first:")
            for f in sorted(df_metric.loc[dup, 'file'].unique()):
                print(f"\t{f}")

        for stat in stats:
            if stat not in df_metric.columns:
                print(f"WARNING: no {stat} column in the {metric} .dat files (was mri_segstats run with --in?)")
                continue
            wide = df_metric.pivot_table(index=index, columns='StructName', values=stat, aggfunc='first', sort=True)
            wide = wide[[r for r in regionOrder if r in wide.columns]].reset_index()
            wide.columns.name = None
            if df_participants is not None:
                wide = df_participants.merge(wide, on='participant_id', how='right')
                front = list(dict.fromkeys(c for c in [split_by, 'group'] if c and c in wide.columns))
                wide = wide[front + [c for c in wide.columns if c not in front]]

            #the segmentation is named in the file unless it is the default aparc+aseg, e.g. dti_FA_wmparc_Mean.csv
            base = prefix + (f'_{_safe(metric)}' if metric and str(metric) != 'nan' else '') \
                + (f'_{_safe(seg)}' if _named_seg(seg) else '') + f'_{_safe(stat)}'
            outFile = os.path.join(out_dir, base + '.csv')
            _write_csv(wide, outFile)
            written.append(outFile)

            if split_by:
                if split_by not in wide.columns:
                    print(f"WARNING: column {split_by} not in participants.tsv, not splitting")
                    continue
                for value, df_g in wide.groupby(split_by, dropna=False):
                    gFile = os.path.join(out_dir, f"{base}_{_safe(split_by)}-{_safe(value)}.csv")
                    _write_csv(df_g, gFile)
                    written.append(gFile)
                    print(f"\t{split_by}={value}: {df_g['participant_id'].nunique()} participants, {len(df_g)} rows")

    return written


if __name__ == '__main__':
    """
    The entry point of this program for command-line utilization.
    """
    options = parser.parse_args()
    include = dict(options.INCLUDEFOR) if options.INCLUDEFOR else options.INCLUDE
    exclude = dict(options.EXCLUDEFOR) if options.EXCLUDEFOR else options.EXCLUDE
    out = organize_segstats(options.DATGLOB, options.OUTDIR, prefix=options.PREFIX, participants_tsv=options.PARTICIPANTS, stats=options.STAT, include=include, exclude=exclude, split_by=options.SPLITBY)
    if not out:
        sys.exit(1)
