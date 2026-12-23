"""Tools chosen for this chip-gauge, in ${CHIP_GAUGE_HOME}/.chip_gauge_tool_config (as .rvx_tool_config of RVX).

The file is written with the default values when it is missing, and a value that is missing is added.
Edit it to change a tool: the tools are chosen here only, not by a variable given to make.

  syn_tool : yosys, or dc (Design Compiler maps; Yosys still reads the RTL and writes the netlist)
  sta_tool : opensta, or pt (PrimeTime and PrimePower)
  dc_path  : dc_shell, for syn_tool dc
  pt_path  : pt_shell, for sta_tool pt
A path is written when PATH finds the command, and left empty when not: an empty one is looked for again
at each read. A path is checked only when its tool is chosen.

Operations (-op)
  show : the file
  get  : the value of -key
  make : the values as make variables (SYN_TOOL:=yosys ...), for $(eval override ...)
"""

import argparse
import os
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = 'chip_gauge_tool_config'
CHOICE_DICT = {'syn_tool': ('yosys', 'dc'), 'sta_tool': ('opensta', 'pt')}
# path: (command, the tool that needs it), and the make variable of the path
PATH_DICT = {'dc_path': ('dc_shell', ('syn_tool', 'dc')), 'pt_path': ('pt_shell', ('sta_tool', 'pt'))}
MAKE_VAR_DICT = {'syn_tool': 'SYN_TOOL', 'sta_tool': 'STA_TOOL', 'dc_path': 'DC_CMD', 'pt_path': 'PT_CMD'}
KEY_LIST = list(CHOICE_DICT) + list(PATH_DICT)


def find(key: str) -> str:
  return shutil.which(PATH_DICT[key][0]) or ''


def write(file: Path, value_dict: dict):
  root = ET.Element(ROOT)
  for key in KEY_LIST:
    ET.SubElement(root, key).text = value_dict[key]
  ET.indent(root, space='  ')
  file.write_text('<?xml version="1.0" ?>\n' + ET.tostring(root, encoding='unicode', short_empty_elements=False) + '\n')


def read(file: Path) -> dict:
  value_dict = {}
  if file.is_file():
    try:
      root = ET.parse(file).getroot()
    except ET.ParseError as e:
      sys.exit(f'[FAIL] {file}: {e}')
    if root.tag != ROOT:
      sys.exit(f'[FAIL] {file}: the root is <{root.tag}>, NOT <{ROOT}>')
    for x in root:
      if x.tag not in KEY_LIST:
        sys.exit(f'[FAIL] {file}: unknown <{x.tag}>, of {" ".join(KEY_LIST)}')
      value_dict[x.tag] = (x.text or '').strip()
  missing_list = [x for x in KEY_LIST if x not in value_dict]
  for key in missing_list:
    value_dict[key] = CHOICE_DICT[key][0] if key in CHOICE_DICT else ''
  for key, choice_list in CHOICE_DICT.items():
    if value_dict[key] not in choice_list:
      sys.exit(f'[FAIL] {file}: <{key}> is {value_dict[key]}, NOT one of {" ".join(choice_list)}')
  found_list = []
  for key in PATH_DICT:
    if not value_dict[key]:
      value_dict[key] = find(key)
      if value_dict[key]:
        found_list.append(key)
  if missing_list or found_list:
    write(file, value_dict)
    print(f'[INFO] {file}: written, {" ".join(missing_list + found_list)}', file=sys.stderr)
  for key, (command, (tool_key, tool)) in PATH_DICT.items():
    if value_dict[tool_key] != tool:
      continue
    path = value_dict[key]
    if not path:
      sys.exit(f'[FAIL] {file}: <{tool_key}> is {tool}, but {command} is NOT found: add it to PATH, or give <{key}>')
    if any(x.isspace() for x in path):
      sys.exit(f'[FAIL] {file}: <{key}> must have no spaces: "{path}"')
    if not (Path(path).is_file() and os.access(path, os.X_OK)):
      sys.exit(f'[FAIL] {file}: <{key}> {path} is NOT an executable file')
  return value_dict


if __name__ == '__main__':
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('-operation', '-op', required=True, choices=('show', 'get', 'make'))
  parser.add_argument('-file', default=str(Path(__file__).resolve().parent.parent / f'.{ROOT}'), help='the config file')
  parser.add_argument('-key', choices=KEY_LIST, help='for -op get')
  args = parser.parse_args()

  file = Path(args.file)
  value_dict = read(file)
  if args.operation == 'show':
    print(f'{file}\n{file.read_text().rstrip()}')
  elif args.operation == 'get':
    if not args.key:
      parser.error('-op get needs -key')
    print(value_dict[args.key])
  else:
    print(' '.join(f'{MAKE_VAR_DICT[x]}:={y}' for x, y in value_dict.items()))
