"""Download open PDKs (standard cell libraries) for synthesis and STA.

Each PDK is a platform directory of OpenROAD-flow-scripts (Liberty, LEF, GDS, ...).
Only the asked platform directories are fetched, by a shallow sparse git checkout of the
repository into <pdk>/.orfs; <pdk>/<name> links to <pdk>/.orfs/flow/platforms/<name>
(a copy where symbolic links are not allowed). Running again adds more PDKs, or with
-rev moves every downloaded PDK to another revision.

Usage:
  python3 pdk_download.py -pdk ./pdk -i nangate45 sky130hd
  python3 pdk_download.py -pdk ./pdk -i all -rev <commit, tag or branch>
  python3 pdk_download.py -list
"""

import argparse
import os
import shutil
import subprocess
import sys

ORFS_URL = 'https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts.git'
ORFS_PLATFORM_DIR = 'flow/platforms'
REPO_DIR_NAME = '.orfs'
DEFAULT_REV = 'master'

PDK_INFO = {
  'nangate45': 'FreePDK45 + Nangate Open Cell Library, 45 nm (educational)',
  'sky130hd': 'SkyWater SKY130, 130 nm, high-density cells',
  'sky130hs': 'SkyWater SKY130, 130 nm, high-speed cells',
  'gf180': 'GlobalFoundries GF180MCU, 180 nm',
  'asap7': 'ASAP7, 7 nm predictive FinFET (academic)',
}


def run_git(repo_dir, *arg_list, capture=False):
  cmd = ['git', '-C', repo_dir] + list(arg_list)
  print('$ ' + ' '.join(cmd), flush=True)
  result = subprocess.run(cmd, stdout=subprocess.PIPE if capture else None, universal_newlines=True)
  if result.returncode != 0:
    sys.exit('[FAIL] %s' % ' '.join(cmd))
  return result.stdout.strip() if capture else None


def parse_pdk_list(name_list):
  if 'all' in name_list:
    return list(PDK_INFO)
  unknown_list = [name for name in name_list if name not in PDK_INFO]
  if unknown_list:
    sys.exit('[FAIL] unknown PDK: %s (available: %s)' % (' '.join(unknown_list), ' '.join(PDK_INFO)))
  return list(dict.fromkeys(name_list))  # drop duplicates, keep order


def checkout(repo_dir, pdk_list, rev):
  if not os.path.isdir(os.path.join(repo_dir, '.git')):
    os.makedirs(repo_dir, exist_ok=True)
    run_git(repo_dir, 'init', '-q')
    run_git(repo_dir, 'remote', 'add', 'origin', ORFS_URL)
    run_git(repo_dir, 'sparse-checkout', 'init', '--cone')
    current_list = []
  else:
    current_list = run_git(repo_dir, 'sparse-checkout', 'list', capture=True).split()
  path_list = sorted(set(current_list) | set('%s/%s' % (ORFS_PLATFORM_DIR, name) for name in pdk_list))
  run_git(repo_dir, 'sparse-checkout', 'set', *path_list)
  # blobs outside the sparse paths are never downloaded
  run_git(repo_dir, 'fetch', '-q', '--depth', '1', '--filter=blob:none', 'origin', rev)
  run_git(repo_dir, 'checkout', '-q', '--force', 'FETCH_HEAD')
  return run_git(repo_dir, 'rev-parse', 'HEAD', capture=True)


def link(pdk_dir, repo_dir, name):
  src = os.path.join(repo_dir, ORFS_PLATFORM_DIR, name)
  dst = os.path.join(pdk_dir, name)
  if not os.path.isdir(src):
    sys.exit('[FAIL] %s is NOT found in this revision' % src)
  if os.path.islink(dst):
    os.remove(dst)
  elif os.path.isdir(dst):
    if not os.path.isfile(os.path.join(dst, '.pdk_download_copy')):
      sys.exit('[FAIL] %s exists and is NOT made by this script: remove it first' % dst)
    shutil.rmtree(dst)
  try:
    os.symlink(os.path.relpath(src, pdk_dir), dst, target_is_directory=True)
  except OSError:  # e.g. Windows without the symbolic link privilege
    shutil.copytree(src, dst)
    open(os.path.join(dst, '.pdk_download_copy'), 'w').close()


def summarize(pdk_dir, name):
  count = {'liberty': 0, 'lef': 0, 'gds': 0}
  for _, _, file_list in os.walk(os.path.join(pdk_dir, name)):
    for f in file_list:
      if f.endswith(('.lib', '.lib.gz')):
        count['liberty'] += 1
      elif f.endswith(('.lef', '.lef.gz')):
        count['lef'] += 1
      elif f.endswith(('.gds', '.gds.gz', '.gds2')):
        count['gds'] += 1
  return ', '.join('%d %s' % (v, k) for k, v in count.items())


def main():
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('-pdk', help='PDK directory, e.g. ./pdk')
  parser.add_argument('-i', nargs='+', metavar='NAME', help='PDKs to download, or all')
  parser.add_argument('-rev', default=DEFAULT_REV, help='OpenROAD-flow-scripts commit, tag or branch (default: %(default)s)')
  parser.add_argument('-list', action='store_true', help='list the available PDKs')
  args = parser.parse_args()

  if args.list:
    for name, info in PDK_INFO.items():
      print('%-12s %s' % (name, info))
    return
  if not args.pdk or not args.i:
    parser.error('-pdk and -i are required')

  pdk_list = parse_pdk_list(args.i)
  pdk_dir = os.path.abspath(args.pdk)
  repo_dir = os.path.join(pdk_dir, REPO_DIR_NAME)
  sha = checkout(repo_dir, pdk_list, args.rev)
  for name in pdk_list:
    link(pdk_dir, repo_dir, name)
  print('OpenROAD-flow-scripts %s (%s)' % (sha, args.rev))
  for name in pdk_list:
    print('%-12s %s: %s' % (name, os.path.join(pdk_dir, name), summarize(pdk_dir, name)))


if __name__ == '__main__':
  main()
