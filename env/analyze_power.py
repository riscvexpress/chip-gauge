"""Analyze the timing and the power of a synthesized netlist.

Operations (-op)
  timing : setup with ideal clocks and without wires (the netlist has no layout) -> timing.rpt
  power  : power with the switching activity of a gate-level simulation (-activity *.saif or *.vcd)
           -> power.rpt (total, and per module down to -depth), activity.rpt (how many pins got an activity)

Tools (-tool)
  opensta : OpenSTA (-sta <sta>)
  pt      : PrimeTime and PrimePower (-pt <pt_shell>), with the same conditions: no wire (PrimeTime would
            otherwise pick a wire load model of the library), the activity of the same file, the same reports.
            It reads the Liberty files itself, and a SAIF file as the simulator writes it.
            -tcl has PrimeTime commands then.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from pdk_config import PdkConfig


def run_sta(args, script: list, output_dir: Path, name: str) -> str:
  script_file = output_dir / f'{name}.tcl'
  log_file = output_dir / f'{name}.log'
  if args.tool == 'pt':
    script_file.write_text('\n'.join(script + ['exit']) + '\n')
    cmd_list = [args.pt, '-f', str(script_file)]
  else:
    script_file.write_text('\n'.join(script) + '\n')
    cmd_list = [args.sta, '-no_splash', '-no_init', '-exit', str(script_file)]
  with open(log_file, 'w') as f:
    exit_code = subprocess.run(cmd_list, stdout=f, stderr=subprocess.STDOUT).returncode
  text = log_file.read_text(errors='replace')
  error_list = [x for x in text.splitlines() if x.startswith('Error')]
  if exit_code != 0 or error_list:
    print('\n'.join(error_list or text.splitlines()[-20:]))
    sys.exit(f'[FAIL] {name}: see {log_file}')
  return text


def load_design(args, pdk: PdkConfig, output_dir: Path) -> list:
  liberty_list = pdk.liberty_list + [output_dir / 'memory.lib']
  if args.tool == 'pt':
    script = [f'set_app_var link_path "* {" ".join(str(x) for x in liberty_list)}"']
  else:
    script = [f'read_liberty {x}' for x in liberty_list]
  script += [f'read_verilog {output_dir / args.top}.v', f'link_design {args.top}', f'read_sdc {Path(args.sdc).resolve()}']
  if args.tool == 'pt':  # without wires, as OpenSTA
    script += ['set all_net [get_nets -hierarchical *]', 'set_load 0 $all_net', 'set_resistance 0 $all_net']
  return script


# recovery and removal of asynchronous resets are listed apart: a reset net is buffered by the layout, not by synthesis
TIMING_PROC = '''
proc worst_slack { group } {
  set path_list [find_timing_paths -path_delay max -path_group $group]
  if { [llength $path_list] == 0 } { return "none" }
  return [get_property [lindex $path_list 0] slack]
}
foreach clk [all_clocks] {
  set name [get_property $clk full_name]
  puts "SETUP $name [get_property $clk period] [worst_slack $name]"
}
puts "RECOVERY [worst_slack asynchronous]"
'''

PT_TIMING_PROC = '''
proc worst_slack { group } {
  if { [sizeof_collection [get_path_groups -quiet $group]] == 0 } { return "none" }
  set path [get_timing_paths -delay_type max -group $group -max_paths 1]
  if { [sizeof_collection $path] == 0 } { return "none" }
  return [get_attribute $path slack]
}
foreach_in_collection clk [all_clocks] {
  set name [get_object_name $clk]
  puts "SETUP $name [get_attribute $clk period] [worst_slack $name]"
}
puts "RECOVERY [worst_slack **async_default**]"
'''


def analyze_timing(args, pdk: PdkConfig, output_dir: Path):
  report = output_dir / 'timing.rpt'
  script = load_design(args, pdk, output_dir)
  if args.tool == 'pt':
    script += [PT_TIMING_PROC,
               f'report_timing -delay_type max -capacitance -transition_time -nets -nosplit > {report}',
               f'report_timing -delay_type min -nosplit >> {report}']
  else:
    script += [TIMING_PROC,
               f'report_checks -path_delay max -fields {{fanout cap slew}} > {report}',
               f'report_checks -path_delay min >> {report}']
  text = run_sta(args, script, output_dir, 'timing')
  is_success = True
  for name, period, slack in re.findall(r'^SETUP (\S+) (\S+) (\S+)', text, re.M):
    if slack == 'none':
      print(f'{name}: no path')
      continue
    is_success &= float(slack) >= 0
    print(f'{name}: period {float(period):.3f} ns, worst setup slack {float(slack):.3f} ns')
  recovery = re.search(r'^RECOVERY (\S+)', text, re.M).group(1)
  if recovery != 'none':
    print(f'asynchronous reset: worst recovery slack {float(recovery):.3f} ns (NOT judged: reset nets are not buffered before layout)')
  print(f'Timing: {"Success" if is_success else "FAIL"} (setup only, ideal clocks, without wires)\nreport: {report}')


# hierarchical instances down to a depth, below the top or below each of root_list, with their power as JSON
HIERARCHY_PROC = '''
proc report_instance_power { depth root_list file } {
  set inst_list {}
  foreach inst [get_cells -hierarchical *] {
    if { ![get_property $inst is_hierarchical] } { continue }
    set name [get_full_name $inst]
    set level [llength [split $name /]]
    if { [llength $root_list] == 0 } {
      if { $depth eq "all" || $level <= $depth } { lappend inst_list $inst }
    }
    foreach root $root_list {
      if { $name eq $root || [string first "$root/" $name] == 0 } {
        if { $depth eq "all" || $level - [llength [split $root /]] <= $depth } { lappend inst_list $inst }
      }
    }
  }
  if { [llength $inst_list] > 0 } { report_power -instances $inst_list -format json -digits 5 > $file }
}
'''


# the same for PrimePower, which has no JSON: total and instances as lines of "<name> internal switching leakage total"
PT_POWER_PROC = '''
proc power_line { name object } {
  set value {}
  foreach key { internal_power switching_power leakage_power total_power } {
    set x [get_attribute -quiet $object $key]
    lappend value [expr { $x eq "" ? 0 : $x }]
  }
  return "$name [join $value]"
}
proc report_instance_power { depth root_list file } {
  set f [open $file w]
  puts $f [power_line TOTAL [current_design]]
  foreach_in_collection inst [get_cells -hierarchical * -filter "is_hierarchical==true"] {
    set name [get_object_name $inst]
    set level [llength [split $name /]]
    set is_listed 0
    if { [llength $root_list] == 0 } {
      if { $depth eq "all" || $level <= $depth } { set is_listed 1 }
    }
    foreach root $root_list {
      if { $name eq $root || [string first "$root/" $name] == 0 } {
        if { $depth eq "all" || $level - [llength [split $root /]] <= $depth } { set is_listed 1 }
      }
    }
    if { $is_listed } { puts $f [power_line $name $inst] }
  }
  close $f
}
'''


# PrimePower writes its power in W
def read_pt_power(power_file: Path):
  total = None
  power_list = []
  for line in power_file.read_text().splitlines():
    name, *value = line.split()
    x = dict(zip(('internal', 'switching', 'leakage', 'total'), (float(v) for v in value)), name=name)
    if name == 'TOTAL':
      total = x['total']
    else:
      power_list.append(x)
  return total, power_list


MIN_ANNOTATED_RATIO = 0.95


# The SAIF reader of OpenSTA differs from what Xcelium writes:
#   it drops the PORT entries, in which the pins of cells are -> NET
#   for (INSTANCE "<module>" <instance>) it takes the module as the instance -> (INSTANCE <instance>)
# Only the pins of cells are converted. They are all pins of the netlist, while a port of a module (named
# <top>__* by synthesize_rtl.py) is a net, whose whole fanout would be visited again at each level.
def convert_saif(activity: Path, output_file: Path, top: str):
  is_cell = False
  with open(activity) as fin, open(output_file, 'w') as fout:
    for line in fin:
      text = line.lstrip()
      if text.startswith('(PORT') and is_cell:
        line = line.replace('(PORT', '(NET', 1)
      elif text.startswith('(INSTANCE "'):
        module = text.split('"')[1]
        is_cell = module != top and not module.startswith(f'{top}__')
        line = re.sub(r'\(INSTANCE "[^"]*"', '(INSTANCE', line, count=1)
      fout.write(line)


# "a/b" is below "a"; an instance hidden by -min_percent hides those below it too, as they are smaller
def power_tree(power_list: list, total: float, min_percent: float, root_list: list) -> str:
  child_dict = {}
  for x in power_list:
    child_dict.setdefault('' if x['name'] in root_list else x['name'].rpartition('/')[0], []).append(x)
  line_list = ['   Internal  Switching    Leakage      Total (Watts)']
  num_hidden = 0

  def add(parent: str, level: int):
    nonlocal num_hidden
    for x in sorted(child_dict.get(parent, []), key=lambda x: -x['total']):
      percent = x['total'] / total * 100 if total else 0
      if percent < min_percent:
        num_hidden += 1
        continue
      value = ' '.join(f'{x[k]:10.3e}' for k in ('internal', 'switching', 'leakage', 'total'))
      line_list.append(f'{value} {percent:5.1f}%  {"  " * level}{x["name"] if x["name"] in root_list else x["name"].rpartition("/")[2]}')
      add(x['name'], level + 1)

  add('', 0)
  if num_hidden:
    line_list.append(f'({num_hidden} modules below {min_percent:g}% are not shown, nor what is in them)')
  return '\n'.join(line_list) + '\n'


# instances of an RTL module in the netlist, without those inside of another one
def find_root_list(args, output_dir: Path) -> list:
  if not args.module or args.module == args.top:
    return []
  info_file = output_dir / 'synthesis.json'
  assert info_file.is_file(), f'{info_file} is NOT found: synthesize again'
  instance_list = json.loads(info_file.read_text())['instance'].get(args.module, [])
  assert instance_list, f'module {args.module} is NOT in the netlist: a wrong name, or it was flattened'
  return [x for x in instance_list if not any(x.startswith(f'{y}/') for y in instance_list)]


def analyze_power(args, pdk: PdkConfig, output_dir: Path):
  activity = Path(args.activity).resolve()
  assert activity.is_file(), f'{activity} is NOT found: run the gate-level simulation first'
  root_list = find_root_list(args, output_dir)
  report_dir = Path(args.report).resolve() if args.report else output_dir
  report_dir.mkdir(parents=True, exist_ok=True)
  report = report_dir / 'power.rpt'
  activity_report = report_dir / 'activity.rpt'
  total_json, instance_json = report_dir / 'power_total.json', report_dir / 'power_instance.json'
  read_cmd = {'.saif': 'read_saif', '.vcd': 'read_vcd', '.gz': 'read_vcd'}[activity.suffix]
  if args.tool == 'pt':
    analyze_power_by_pt(args, pdk, output_dir, activity, read_cmd, root_list, report_dir)
    return
  is_saif = activity.suffix == '.saif'
  if is_saif:
    converted = report_dir / 'activity_for_sta.saif'
    convert_saif(activity, converted, args.top)
    activity = converted
  script = load_design(args, pdk, output_dir)
  script += [f'{read_cmd} -scope {args.scope} {activity}',
             f'source {Path(args.tcl).resolve()}' if args.tcl else '',
             f'report_activity_annotation > {activity_report}',
             'report_activity_annotation',
             f'report_power -digits 4 > {report}',
             'report_power -digits 4',
             HIERARCHY_PROC,
             f'report_power -format json -digits 5 > {total_json}',
             f'report_instance_power {args.depth} {{{" ".join(root_list)}}} {instance_json}']
  instance_json.unlink(missing_ok=True)
  text = run_sta(args, script, report_dir, 'power')
  if is_saif:
    converted.unlink()
  print(text.rstrip())
  total = json.loads(total_json.read_text())['Total']['total']
  if instance_json.is_file():
    # an escaped name has backslashes, which are not JSON
    write_power_tree(args, report, json.loads(instance_json.read_text().replace('\\', '')), total, root_list)
  total_json.unlink()
  instance_json.unlink(missing_ok=True)
  # a pin without activity gets a default one: the power would look right but mean nothing
  num = {x: int(y) for x, y in re.findall(r'^(\w+)\s+(\d+)\s*$', activity_report.read_text(), re.M)}
  num_unannotated = num.pop('unannotated', 0)
  num_annotated = sum(num.values())
  check_annotation(args, report, num_annotated, num_annotated + num_unannotated, 'pins')


def write_power_tree(args, report: Path, power_list: list, total: float, root_list: list):
  title = ''
  if root_list:
    module_total = sum(x['total'] for x in power_list if x['name'] in root_list)
    title = f'{args.module}: {module_total:.4e} Watts in {len(root_list)} instance(s), {module_total / total * 100 if total else 0:.1f}% of {args.top}\n'
    total = module_total
  tree = title + power_tree(power_list, total, args.min_percent, root_list)
  with open(report, 'a') as f:
    f.write('\n' + tree)
  print('\n' + tree.rstrip())


def check_annotation(args, report: Path, num_annotated: int, num_total: int, kind: str):
  ratio = num_annotated / max(1, num_total)
  print(f'\nactivity: {ratio*100:.1f}% of {num_total} {kind} are from the simulation')
  if ratio < MIN_ANNOTATED_RATIO:
    report.unlink()
    sys.exit(f'[FAIL] too few {kind} have an activity: check -scope {args.scope}')
  print(f'\nreport: {report}')


def analyze_power_by_pt(args, pdk: PdkConfig, output_dir: Path, activity: Path, read_cmd: str, root_list: list, report_dir: Path):
  report = report_dir / 'power.rpt'
  activity_report = report_dir / 'activity.rpt'
  power_file = report_dir / 'power_instance.txt'
  script = load_design(args, pdk, output_dir)
  script += ['set_app_var power_enable_analysis true',
             'set_app_var power_analysis_mode averaged',
             f'{read_cmd} -strip_path {args.scope} {activity}',
             f'source {Path(args.tcl).resolve()}' if args.tcl else '',
             f'report_switching_activity > {activity_report}',
             'update_power',
             f'report_power -significant_digits 4 > {report}',
             'report_power -significant_digits 4',
             PT_POWER_PROC,
             f'report_instance_power {args.depth} {{{" ".join(root_list)}}} {power_file}']
  text = run_sta(args, script, report_dir, 'power')
  # the report of report_power, without the commands that pt_shell echoes after it
  start = text.find('Report : Averaged Power')
  print(text[start:text.find('\nproc power_line', start)].rstrip())
  total, power_list = read_pt_power(power_file)
  power_file.unlink()
  if args.depth != '0' or root_list:
    write_power_tree(args, report, power_list, total, root_list)
  # nets whose activity is from the file, of all
  m = re.search(r'^\s*Nets\s+(\d+)\(.*\s(\d+)\s*$', activity_report.read_text(), re.M)
  check_annotation(args, report, int(m.group(1)), int(m.group(2)), 'nets')


if __name__ == '__main__':
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('-operation', '-op', required=True, choices=('timing', 'power'))
  parser.add_argument('-tool', default='opensta', choices=('opensta', 'pt'), help='OpenSTA or PrimeTime')
  parser.add_argument('-sta', default='sta', help='OpenSTA command')
  parser.add_argument('-pt', default='pt_shell', help='PrimeTime command, for -tool pt')
  parser.add_argument('-pdk', required=True, help='PDK name')
  parser.add_argument('-pdk_dir', required=True, help='directory of PDKs')
  parser.add_argument('-top', required=True, help='top module name')
  parser.add_argument('-sdc', required=True, help='clock definition')
  parser.add_argument('-activity', help='switching activity: *.saif or *.vcd')
  parser.add_argument('-scope', help='instance of the top module in the activity file, e.g. TB/i_platform/i_rtl')
  parser.add_argument('-output', '-o', required=True, help='output directory of synthesize_rtl.py')
  parser.add_argument('-report', help='directory of the power report (default: output)')
  parser.add_argument('-module', help='RTL module whose power is reported (default: the whole netlist)')
  parser.add_argument('-depth', default='1', help='levels of the hierarchy in the power report: 0 (total only), 1, 2, ... or all')
  parser.add_argument('-min_percent', type=float, default=0, help='modules below this percentage of the total are not reported')
  parser.add_argument('-tcl', help='commands of the tool to run before the power analysis')
  args = parser.parse_args()
  if args.depth != 'all' and not args.depth.isdigit():
    parser.error(f'-depth must be a number or all: {args.depth}')
  if args.tcl and not Path(args.tcl).is_file():
    parser.error(f'-tcl {args.tcl} is NOT found')

  output_dir = Path(args.output).resolve()
  pdk = PdkConfig(args.pdk, args.pdk_dir)
  if args.operation == 'timing':
    analyze_timing(args, pdk, output_dir)
  else:
    assert args.activity and args.scope, '-activity and -scope are required'
    analyze_power(args, pdk, output_dir)
