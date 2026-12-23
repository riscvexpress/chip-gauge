"""Copy private PDKs (<access>private</access>: under an NDA, so not downloadable) from where they are kept.

The files of <liberty> and <techmap> in <pdk_info> of imp_class/<name>/*.xml are searched by their names
anywhere under the source directory, as they are or gzipped (<name>.gz), and copied into <pdk>/<name>.
Where they are kept is not recorded: give the directory that has them, e.g. a backup or a chip project.

A Liberty file is copied with its NLDM tables only: the CCS, CCS noise and LVF (ocv_*) groups are left out,
as neither Yosys nor this flow uses them, and they make a library ten times larger.
A file that is copied already (same time as its source) is skipped.

Usage:
  python3 pdk_copy.py -pdk ./pdk -src <dir of the original PDKs> -i sec28fds tsmc130
  python3 pdk_copy.py -pdk ./pdk -src <dir of the original PDKs> -i all
  python3 pdk_copy.py -list
"""

import argparse
import gzip
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / 'env'))
from pdk_config import IMP_CLASS_PATH, read_access, read_pdk_info  # noqa: E402

# groups of current source models (CCS), noise (CCSN) and statistical variation (LVF)
STRIP_GROUP = re.compile(r'\s*(ocv_\w+|ccsn_\w+|receiver_capacitance\w*|output_current_\w+|output_voltage_\w+|'
                         r'propagated_noise_\w+|noise_lut\w*|active_input_ccb|active_output_ccb|propagating_ccb|'
                         r'input_ccb|output_ccb|dc_current|normalized_driver_waveform|dynamic_current|'
                         r'leakage_current|intrinsic_parasitic|pg_current|compact_ccs_\w+)\s*\(')


def private_pdk_list() -> list:
  result = []
  for path in sorted(IMP_CLASS_PATH.iterdir()):
    if path.is_dir() and list(path.glob('*.xml')) and read_access(path.name) != 'public':
      try:
        read_pdk_info(path.name)
      except AssertionError:
        continue
      result.append(path.name)
  return result


def file_list(name: str) -> list:
  info = read_pdk_info(name)
  return info['liberty'] + info['techmap']


# file name -> paths under src_dir that have it, as it is or gzipped
def search(src_dir: Path, name_set: set) -> dict:
  result = {x: [] for x in name_set}
  for root, dir_list, base_list in os.walk(src_dir):
    dir_list[:] = [x for x in dir_list if not x.startswith('.')]
    for base in base_list:
      name = base[:-3] if base.endswith('.gz') else base
      if name in result:
        result[name].append(Path(root) / base)
  return result


def copy_liberty(src: Path, dst: Path):
  tmp = dst.with_name(dst.name + '.tmp')
  depth = 0  # of the group being left out
  is_continued = False  # an attribute being left out goes on in the next line (\)
  with (gzip.open(src, 'rt', errors='replace') if src.suffix == '.gz' else open(src, errors='replace')) as fin, \
       open(tmp, 'w') as fout:
    for line in fin:
      if depth:
        depth += line.count('{') - line.count('}')
        continue
      if is_continued:
        is_continued = line.rstrip().endswith('\\')
        continue
      if STRIP_GROUP.match(line):
        depth = max(0, line.count('{') - line.count('}'))
        is_continued = not depth and line.rstrip().endswith('\\')
        continue
      fout.write(line)
  tmp.replace(dst)


def copy_pdk(name: str, pdk_dir: Path, src_dict: dict):
  dst_dir = pdk_dir / name
  info = read_pdk_info(name)
  name_list = info['liberty'] + info['techmap']
  found = {x: src_dict[x] for x in name_list if src_dict[x]}
  if not found:
    state = 'copied already' if all((dst_dir / x).is_file() for x in name_list) else 'NOT in the source directory'
    print(f'{name:<10} skipped: {state}')
    return
  missing = [x for x in name_list if x not in found]
  if missing:
    sys.exit(f'[FAIL] {name}: NOT found in the source directory: {" ".join(missing)}')
  dst_dir.mkdir(parents=True, exist_ok=True)
  num_copied = 0
  for base, src_list in found.items():
    if len({x.stat().st_size for x in src_list}) > 1:
      sys.exit(f'[FAIL] {name}: {base} differs between ' + ' '.join(str(x) for x in src_list))
    src = src_list[0]
    dst = dst_dir / base
    mtime = src.stat().st_mtime
    if dst.is_file() and int(dst.stat().st_mtime) == int(mtime):
      continue
    print(f'{name:<10} {src} -> {dst}')
    if base in info['liberty']:
      copy_liberty(src, dst)
    else:
      shutil.copyfile(src, dst)
    os.utime(dst, (mtime, mtime))
    num_copied += 1
  size = sum(os.path.getsize(dst_dir / x) for x in name_list)
  print(f'{name:<10} {dst_dir}: {len(name_list)} files ({num_copied} copied now), {size/2**20:.0f} MB')


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('-pdk', help='PDK directory, e.g. ./pdk')
  parser.add_argument('-src', help='directory to search for the files of the PDKs')
  parser.add_argument('-i', nargs='+', metavar='NAME', help='PDKs to copy, or all')
  parser.add_argument('-list', action='store_true', help='list the private PDKs')
  args = parser.parse_args()

  available_list = private_pdk_list()
  if args.list:
    print(' '.join(available_list))
    return
  if not (args.pdk and args.src and args.i):
    parser.error('-pdk, -src and -i are required')
  name_list = available_list if 'all' in args.i else args.i
  unknown = [x for x in name_list if x not in available_list]
  if unknown:
    sys.exit(f'[FAIL] not a private PDK with <pdk_info>: {" ".join(unknown)} (available: {" ".join(available_list)})')
  src_dir = Path(args.src).resolve()
  assert src_dir.is_dir(), f'{src_dir} is NOT found'
  src_dict = search(src_dir, {x for name in name_list for x in file_list(name)})
  for name in name_list:
    copy_pdk(name, Path(args.pdk).resolve(), src_dict)


if __name__ == '__main__':
  main()
