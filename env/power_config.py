"""Measure power as a JSON file of an imp directory says: which application, over which period, and how to report it.

"make power_config" writes such files with a GUI, and "make power JSON=<file>" measures with one of them.
An item that is missing has its default.
A POWER_* variable or BUILD_MODE given to make (make power JSON=<file> POWER_DEPTH=3) comes first.

Operations (-op)
  syn_option    : print the options of synthesize_rtl.py, for make syn_gate JSON=<file>
  power         : gate-level simulation and power analysis -> <power_dir>/<name of the JSON file>/saif and report
  clean_power   : remove <power_dir>/<name of the JSON file>
  analyze_power : only the analysis again, with the activity recorded before
"""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

SIGNAL = r'[A-Za-z_]\w*(\.[A-Za-z_]\w*(\[\d+\])*)+'
APP_START, TIME_0, APP_END = 'app_start', 'time_0', 'app_end'
BUILD_MODE_LIST = ('release', 'debug')

DEFAULT = {
  'app': '',
  'flatten': False,         # make syn_gate: without the hierarchy, except of the module of "top"
  'period_percent': 100,    # make syn_gate: clock period to synthesize for, in % of the real one
  'build_mode': 'release',
  'start': APP_START,       # app_start, time_0 (including the reset), or a signal that becomes 1
  'start_delay_ns': 0,
  'end': APP_END,           # app_end, or a signal that becomes 1
  'duration_ns': None,      # null: no limit
  'top': '',                # RTL module to measure; empty: all of <PLATFORM>_RTL
  'depth': 1,               # 0: only the total, or "all"
  'min_percent': 0,
  'sta_command': [],        # OpenSTA commands to run before the analysis
}
# a change of these needs a new simulation
SIMULATION_KEY = ('app', 'build_mode', 'start', 'start_delay_ns', 'end', 'duration_ns')


def is_number(value) -> bool:
  return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < float('inf')


def check(config: dict, app_list: list = None) -> list:
  error_list = [f'{x}: unknown item' for x in config if x not in DEFAULT]
  c = {**DEFAULT, **config}

  def need(is_valid, key, what):
    if not is_valid:
      error_list.append(f'{key}: {json.dumps(c[key])} is not {what}')

  def is_signal(value):
    return isinstance(value, str) and re.fullmatch(SIGNAL, value)

  if app_list is None:
    need(isinstance(c['app'], str) and re.fullmatch(r'\w[\w.-]*', c['app']), 'app', 'the name of an application')
  else:
    need(c['app'] in app_list, 'app', f'an application of the platform ({" ".join(app_list)})')
  need(isinstance(c['flatten'], bool), 'flatten', 'true or false')
  need(is_number(c['period_percent']) and 0 < c['period_percent'] <= 100, 'period_percent', 'a percentage above 0')
  need(isinstance(c['top'], str) and re.fullmatch(r'\w*', c['top']), 'top', 'the name of an RTL module')
  need(c['build_mode'] in BUILD_MODE_LIST, 'build_mode', ' or '.join(BUILD_MODE_LIST))
  need(c['start'] in (APP_START, TIME_0) or is_signal(c['start']), 'start', f'{APP_START}, {TIME_0} or a signal, e.g. TOP.i_dut.start')
  need(c['end'] == APP_END or is_signal(c['end']), 'end', f'{APP_END} or a signal, e.g. TOP.i_dut.done')
  need(is_number(c['start_delay_ns']), 'start_delay_ns', 'a time in ns')
  need(c['duration_ns'] is None or (is_number(c['duration_ns']) and c['duration_ns'] > 0), 'duration_ns', 'a time in ns, or null for no limit')
  need(c['depth'] == 'all' or (is_number(c['depth']) and isinstance(c['depth'], int)), 'depth', 'a number or "all"')
  need(is_number(c['min_percent']) and c['min_percent'] <= 100, 'min_percent', 'a percentage')
  need(isinstance(c['sta_command'], list) and all(isinstance(x, str) for x in c['sta_command']), 'sta_command', 'a list of commands')
  return error_list


def load(path: Path) -> dict:
  config = json.loads(path.read_text(encoding='utf8'))
  if not isinstance(config, dict):
    raise ValueError('it is not a JSON object')
  return config


def save(path: Path, config: dict):
  path.write_text(json.dumps({**DEFAULT, **config}, indent=2, ensure_ascii=False) + '\n', encoding='utf8')


# variables of Makefile.imp_pdk.template; the start and the end of an application are its own defaults
def make_variable_dict(config: dict) -> dict:
  c = {**DEFAULT, **config}
  result = {'BUILD_MODE': c['build_mode'], 'POWER_START_DELAY': c['start_delay_ns'], 'POWER_TOP': c['top'], 'POWER_DEPTH': c['depth'], 'POWER_MIN_PERCENT': c['min_percent'],
            'POWER_DURATION': '' if c['duration_ns'] is None else c['duration_ns']}
  if c['start'] != APP_START:
    result['POWER_START_SIGNAL'] = '' if c['start'] == TIME_0 else c['start']
  if c['end'] != APP_END:
    result['POWER_END_SIGNAL'] = c['end']
  return result


# variables given to the make that runs this script: they are in MAKEFLAGS, after "--"
def user_variable_set() -> set:
  word_list = shlex.split(os.environ.get('MAKEFLAGS', ''))
  return {x.split('=')[0] for x in word_list if re.match(r'\w+=', x)}


# the only one of the directory if none is given
def find_config_file(name: str) -> Path:
  file_list = sorted(Path('.').glob('*.json'))
  hint = f'JSON files here: {" ".join(x.name for x in file_list)}' if file_list else 'write one with "make power_config"'
  if not name:
    if len(file_list) != 1:
      sys.exit(f'[FAIL] JSON=<file> is required ({hint})')
    return file_list[0]
  if not Path(name).is_file():
    sys.exit(f'[FAIL] {name} is NOT found ({hint})')
  return Path(name)


# the netlist must be the one that the file asks for: the simulation is long, so it is checked before
def check_netlist(args, config: dict, config_file: Path):
  hint = f'run make syn_gate JSON={config_file}'
  info_file = Path(args.syn_dir) / 'synthesis.json'
  if not info_file.is_file():
    sys.exit(f'[FAIL] no netlist: {hint}')
  info = json.loads(info_file.read_text())
  if info['flatten'] != config['flatten']:
    sys.exit(f'[FAIL] the netlist is {"" if info["flatten"] else "NOT "}flattened, unlike in {config_file}: {hint}')
  used_percent = info.get('period_percent', 100)
  if used_percent != config['period_percent']:
    sys.exit(f'[FAIL] the netlist was synthesized for {used_percent:g}% of the clock period, not {config["period_percent"]:g}% as in {config_file}: {hint}')
  if config['top'] and config['top'] != args.syn_top and config['top'] not in info['instance']:
    # the names are lost if everything was flattened
    if info['flatten'] or config['top'] in info['module']:
      sys.exit(f'[FAIL] module {config["top"]} is NOT in the netlist (flattened, optimized away, or a wrong name): {hint}')
    sys.exit(f'[FAIL] {args.syn_top} has no module {config["top"]}')


# the JSON file itself is kept, and may be gone already
def clean(args) -> int:
  config_file = Path(args.i) if args.i else find_config_file(args.i)
  if config_file.suffix != '.json':
    sys.exit(f'[FAIL] {config_file} is not a *.json')
  result_dir = Path(args.power_dir) / config_file.stem
  if result_dir.is_dir():
    shutil.rmtree(result_dir)
    print(f'removed: {result_dir}')
  return 0


def run(args) -> int:
  if args.op == 'clean_power':
    return clean(args)
  config_file = find_config_file(args.i)
  try:
    config = load(config_file)
  except ValueError as error:
    sys.exit(f'[FAIL] {config_file}: {error}')
  error_list = check(config, args.app)
  if error_list:
    sys.exit('\n'.join(f'[FAIL] {config_file}: {x}' for x in error_list))
  config = {**DEFAULT, **config}
  if args.op == 'syn_option':
    option_list = [f'-period_percent {config["period_percent"]}']
    if config['flatten']:
      option_list.append('--flatten')
      if config['top'] not in ('', args.syn_top):
        option_list.append(f'-keep_module {config["top"]}')
    print(' '.join(option_list))
    return 0
  check_netlist(args, config, config_file)

  result_dir = Path(args.power_dir) / config_file.stem
  used_file = result_dir / 'config.json'
  if args.op == 'analyze_power':
    if not used_file.is_file():
      sys.exit(f'[FAIL] {result_dir} has no result: run make power JSON={config_file} first')
    used = {**DEFAULT, **load(used_file)}
    changed = [x for x in SIMULATION_KEY if used[x] != config[x]]
    if changed:
      sys.exit(f'[FAIL] {" ".join(changed)} of {config_file} changed after the simulation: run make power JSON={config_file}')

    if (Path(args.syn_dir) / 'synthesis.json').stat().st_mtime > used_file.stat().st_mtime:
      sys.exit(f'[FAIL] the netlist was synthesized again after the simulation: run make power JSON={config_file}')

  variable_dict = make_variable_dict(config)
  result_dir.mkdir(parents=True, exist_ok=True)
  tcl_file = result_dir / 'sta_command.tcl'
  if not config['sta_command']:
    tcl_file.unlink(missing_ok=True)
  else:
    tcl_file.write_text('\n'.join(config['sta_command']) + '\n')
    variable_dict['POWER_STA_TCL'] = tcl_file
  for name in user_variable_set() & set(variable_dict):
    del variable_dict[name]
  variable_dict['POWER_NAME'] = config_file.stem
  if args.op == 'power':
    used_file.unlink(missing_ok=True)  # the old result is going to be replaced
  print(f'{config_file}: {config["app"]} -> {result_dir}', flush=True)
  exit_code = subprocess.run(['make', '--no-print-directory', f'{config["app"]}.{args.op}'] + [f'{x}={y}' for x, y in variable_dict.items()]).returncode
  if exit_code == 0:
    shutil.copyfile(config_file, used_file)
  return exit_code


if __name__ == '__main__':
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('-op', required=True, choices=('syn_option', 'clean_power', 'power', 'analyze_power'))
  parser.add_argument('-i', help='JSON file (default: the only *.json of the current directory)')
  parser.add_argument('-app', nargs='*', default=[], help='applications of the platform')
  parser.add_argument('-syn_top', required=True, help='top module of the netlist')
  parser.add_argument('-syn_dir', required=True, help='directory of the netlist')
  parser.add_argument('-power_dir', required=True, help='directory of the power results')
  sys.exit(run(parser.parse_args()))
