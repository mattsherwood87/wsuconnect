#!/resshare/python3_venv/bin/python
# the command above ^^^ sets python 3.12.3 as the interpreter for this program

# Copywrite Matthew Sherwood (matt.sherwood@wright.edu, matthew.sherwood.7.ctr@us.af.mil)
# Created on 18 Sep 2025
#
# Modified on 
VERSION = '1.0.0'
DATE = '18 September 2025'

import argparse

#input argument parser
parser = argparse.ArgumentParser('Moves or copies input (source) directories to a single output directory.')
parser.add_argument('-s','--seg', required=True,action='store', dest="INSEG", help="input directories to copy", default=None)
parser.add_argument('-i','--in-file', required=True,action='store', dest="INFILE", help="input directories to copy", default=None)
parser.add_argument('-o','--out-dir', required=True,action='store', dest="OUTDIR", help="input directories to copy", default=None)
parser.add_argument('--overwrite', action='store_true', dest="OVERWRITE", help="input directories to copy", default=False)
   


# *******************  MAIN  ********************    
def compute_segstats(in_file: str, in_seg: str, out_dir: str, overwrite: str=False): 
    """
    Moves or copies input (source) directories to a single output directory.

    :param INDIR: fullpath to input (source) directory(ies)
    :type INDIR: str

    :raises Exception: generic error from attenpted deletion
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

    #resample the input to the FreeSurfer T1.mgz grid; write to a temporary name first
    #so a partly written file is never picked up by another job
    if not os.path.isfile(outFile) or overwrite:
        tmpFile = outFile.replace('.nii.gz',f'_tmp{os.getpid()}.nii.gz')
        subprocess.run(['mri_vol2vol','--mov',in_file,'--targ',targFile,'--regheader','--o',tmpFile,'--no-save-reg'],check=True)
        os.replace(tmpFile,outFile)
        print('SUCCESS: moved input file to ' + targFile)

    if not os.path.isfile(datFile) or overwrite:
        tmpDat = datFile.replace('.dat',f'_tmp{os.getpid()}.dat')
        subprocess.run(['mri_segstats','--seg',in_seg,'--nonempty','--ctab-default','--in',outFile,'--sum',tmpDat],check=True)
        os.replace(tmpDat,datFile)
        print(f"Output stats saved to: {datFile}")


if __name__ == '__main__':
    """
    The entry point of this program for command-line utilization.
    """

    options = parser.parse_args()
    compute_segstats(options.INFILE,options.INSEG,options.OUTDIR,options.OVERWRITE)