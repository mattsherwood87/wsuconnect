#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Copywrite Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 18 Sep 2025
#
# Modified on 16 Dec 2026 - .dat named after the segmentation; --mul to keep precision of small values
VERSION = '1.1.0'
DATE = '16 December 2026'

import argparse

#input argument parser
parser = argparse.ArgumentParser(description='Resample an image to the FreeSurfer T1.mgz grid and compute mri_segstats within a FreeSurfer segmentation (e.g. aparc+aseg or wmparc).')
parser.add_argument('-s','--seg', required=True,action='store', dest="INSEG", help="fullpath to the FreeSurfer segmentation (e.g. aparc+aseg.mgz or wmparc.mgz)", default=None)
parser.add_argument('-i','--in-file', required=True,action='store', dest="INFILE", help="fullpath to the input image (must have a space- entity)", default=None)
parser.add_argument('-o','--out-dir', required=True,action='store', dest="OUTDIR", help="output directory for the .dat file", default=None)
parser.add_argument('--mul', action='store', dest="MUL", type=float, help="multiply the input by this value before mri_segstats (e.g. 1000 for MD/AD/RD in mm2/s, which mri_segstats would round to 4 decimals); connect_organize_segstats divides it back out", default=None)
parser.add_argument('--overwrite', action='store_true', dest="OVERWRITE", help="recompute the resampled image and the .dat file", default=False)


def dat_multiplier(dat_file: str) -> float:
    """
    Read the ``--mul`` value from the ``# cmdline`` line of an mri_segstats .dat file.

    :param dat_file: fullpath to the .dat file
    :type dat_file: str

    :return: the multiplier (1.0 when mri_segstats ran without --mul)
    :rtype: float
    """
    with open(dat_file) as f:
        for line in f:
            if not line.startswith('#'):
                break
            if line.startswith('# cmdline'):
                parts = line.split()
                if '--mul' in parts:
                    return float(parts[parts.index('--mul') + 1])
                return 1.0
    return 1.0


# *******************  MAIN  ********************
def compute_segstats(in_file: str, in_seg: str, out_dir: str, overwrite: bool=False, mul: float=None):
    """
    Resample an image to the FreeSurfer T1.mgz grid (``space-<label>`` becomes ``space-FS<label>``)
    and compute mri_segstats within a FreeSurfer segmentation. The summary is written to
    ``<out_dir>/<resampled name>_<segmentation>.dat``.

    :param in_file: fullpath to the input image (must have a space- entity)
    :type in_file: str

    :param in_seg: fullpath to the FreeSurfer segmentation, e.g. aparc+aseg.mgz or wmparc.mgz
    :type in_seg: str

    :param out_dir: output directory for the .dat file
    :type out_dir: str

    :param overwrite: recompute the resampled image and the .dat file, defaults to False
    :type overwrite: bool, optional

    :param mul: multiply the input by this value before mri_segstats, which writes 4 decimals
        (e.g. 1000 for diffusivities around 0.0008 mm2/s); the value is kept in the .dat
        ``# cmdline`` line and divided back out by organize_segstats, defaults to None
    :type mul: float, optional

    :raises ValueError: the input file has no space- entity
    """
    import os
    import subprocess
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)

    if 'space-' not in os.path.basename(in_file):
        raise ValueError(f"input file has no space- entity, cannot name the resampled file: {in_file}")
    outFile = os.path.join(os.path.dirname(in_file),os.path.basename(in_file).replace('space-','space-FS'))
    #name the .dat after the segmentation, e.g. _aparc+aseg.dat or _wmparc.dat
    segName = os.path.basename(in_seg).replace('.nii.gz','').replace('.mgz','')
    datFile = os.path.join(out_dir,os.path.basename(outFile).replace('.nii.gz',f'_{segName}.dat'))
    targFile = os.path.join(os.path.dirname(in_seg),'T1.mgz')
    mul = float(mul) if mul else 1.0

    #resample the input to the FreeSurfer T1.mgz grid; write to a temporary name first
    #so a partly written file is never picked up by another job
    if not os.path.isfile(outFile) or overwrite:
        tmpFile = outFile.replace('.nii.gz',f'_tmp{os.getpid()}.nii.gz')
        subprocess.run(['mri_vol2vol','--mov',in_file,'--targ',targFile,'--regheader','--o',tmpFile,'--no-save-reg'],check=True)
        os.replace(tmpFile,outFile)
        print('SUCCESS: moved input file to ' + targFile)

    #recompute when the .dat is missing or was made with another multiplier
    if os.path.isfile(datFile) and not overwrite and dat_multiplier(datFile) != mul:
        print(f"{datFile} was computed with --mul {dat_multiplier(datFile):g}, recomputing with --mul {mul:g}")
        overwrite = True
    if not os.path.isfile(datFile) or overwrite:
        tmpDat = datFile.replace('.dat',f'_tmp{os.getpid()}.dat')
        cmd = ['mri_segstats','--seg',in_seg,'--nonempty','--ctab-default','--in',outFile,'--sum',tmpDat]
        if mul != 1.0:
            cmd.extend(['--mul',f'{mul:g}'])
        subprocess.run(cmd,check=True)
        os.replace(tmpDat,datFile)
        print(f"Output stats saved to: {datFile}")


if __name__ == '__main__':
    """
    The entry point of this program for command-line utilization.
    """

    options = parser.parse_args()
    compute_segstats(options.INFILE,options.INSEG,options.OUTDIR,options.OVERWRITE,options.MUL)
