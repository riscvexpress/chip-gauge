"""Synthesize RTL to a gate-level netlist of a PDK.

Tools (-tool)
  yosys : Yosys from the RTL to the netlist
  dc    : Design Compiler maps it (-dc <dc_shell>); Yosys still elaborates the RTL before, and finishes the
          netlist after, so that both tools see the same design: memories, hierarchy and names
          The libraries are compiled to <pdk>/<name>/db/<liberty>.db once, for DC needs them so.

Operations (-op)
  copy       : the RTL files that <top> needs -> <output>/rtl/src and include, and source_list.txt (where they are from)
  synthesize : RTL -> <output>/<top>.v (netlist), cells.v and memory.v (simulation models),
               memory.lib, area.rpt, synthesis.json (how it was synthesized, and where each module is in the netlist)
  report     : print the summary of the last synthesis

A memory cell (-memory_module) is not synthesized nor measured: it becomes an ideal macro, see generate_memory_model.py.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from generate_cell_model import generate_cell_model
from generate_memory_model import generate_liberty, generate_verilog, memory_cell_name, parse_parameter
from liberty_util import remove_group
from pdk_config import PdkConfig

RTL_EXT_LIST = ('.v', '.sv')


def run_tool(cmd_list: list, log_file: Path):
  with open(log_file, 'w') as f:
    exit_code = subprocess.run([str(x) for x in cmd_list], stdout=f, stderr=subprocess.STDOUT).returncode
  if exit_code != 0:
    line_list = log_file.read_text(errors='replace').splitlines()
    print('\n'.join([x for x in line_list if 'error' in x.lower()][:20] or line_list[-20:]))
    sys.exit(f'[FAIL] {cmd_list[0]}: see {log_file}')


def run_yosys(args, script: list, output_dir: Path, name: str):
  script_file = output_dir / f'{name}.ys'
  log_file = output_dir / f'{name}.log'
  script_file.write_text('\n'.join(x for x in script if x) + '\n')
  run_tool([args.yosys, '-s', script_file], log_file)
  # yosys only warns when it cuts or extends a connection to fit a black box
  error_list = [x for x in log_file.read_text(errors='replace').splitlines() if 'Resizing cell port' in x]
  if error_list:
    print('\n'.join(error_list[:20]))
    sys.exit(f'[FAIL] port width mismatch: see {log_file}')


# only the files that the top module may reach: the libraries have files for other platforms and for simulation
class SourceList:
  def __init__(self, source_list: list, include_list: list):
    self.include_list = [x for x in dict.fromkeys(include_list) if os.path.isdir(x)]
    self.text_cache = {}
    self.module_dict = {}
    self.include_dict = {}
    for source in dict.fromkeys(source_list):  # the first definition wins
      path = Path(source)
      file_list = [path] if path.is_file() else sorted(path.glob('**/*'))
      for file in file_list:
        if file.suffix in RTL_EXT_LIST and file.is_file():
          for name in re.findall(r'^\s*(?:module|package)\s+(?:automatic\s+)?(\w+)', self.read(file), re.M):
            self.module_dict.setdefault(name, file)
    for directory in self.include_list:
      for file in sorted(Path(directory).iterdir()):
        self.include_dict.setdefault(file.name, file)

  def read(self, file: Path) -> str:
    if file not in self.text_cache:
      self.text_cache[file] = re.sub(r'//[^\n]*|/\*.*?\*/', '', file.read_text(errors='ignore'), flags=re.S) if file.is_file() else ''
    return self.text_cache[file]

  def word_set(self, file: Path) -> set:
    result = set()
    visited = set()
    todo = [file]
    while todo:
      current = todo.pop()
      if current in visited:
        continue
      visited.add(current)
      text = self.read(current)
      result.update(re.findall(r'\b[A-Za-z_]\w*\b', text))
      todo += [self.include_dict[x] for x in re.findall(r'`include\s+"([^"]+)"', text) if x in self.include_dict]
    return result

  def reachable_file_list(self, top: str) -> list:
    assert top in self.module_dict, f'top module {top} is NOT found'
    result = {}
    todo = [top]
    while todo:
      file = self.module_dict[todo.pop()]
      if file in result:
        continue
      result[file] = None
      todo += [x for x in sorted(self.word_set(file)) if x in self.module_dict]
    return list(result)


# files that a file includes, found as a compiler does: in its own directory first
def included_file_list(source: SourceList, file: Path) -> list:
  result = []
  for name in re.findall(r'`include\s+"([^"]+)"', source.read(file)):
    for path in [file.parent / name] + [Path(x) / name for x in source.include_list]:
      if path.is_file():
        result.append((name, path))
        break
  return result


def copy_rtl(args, output_dir: Path):
  source = SourceList(args.source, args.include)
  rtl_file_list = source.reachable_file_list(args.top)
  copy_dict = {}  # path in the copy -> original
  for file in rtl_file_list:
    name = Path('src') / file.name
    index = 0
    while name in copy_dict:
      index += 1
      name = Path('src') / f'{file.stem}__{index}{file.suffix}'
    copy_dict[name] = file
  todo = list(rtl_file_list)
  visited = set()
  while todo:
    file = todo.pop()
    if file in visited:
      continue
    visited.add(file)
    for name, path in included_file_list(source, file):
      name = Path('include') / name
      assert '..' not in name.parts, f'{file} includes {name.name} by a relative path: NOT supported'
      original = copy_dict.setdefault(name, path)
      assert original.read_bytes() == path.read_bytes(), f'{name.name} is ambiguous: {original} and {path}'
      todo.append(path)

  # the old copy is replaced only by a complete one
  rtl_dir, new_dir = output_dir / 'rtl', output_dir / 'rtl.new'
  if new_dir.exists():
    shutil.rmtree(new_dir)
  for name in ('src', 'include'):
    (new_dir / name).mkdir(parents=True)
  for name, file in copy_dict.items():
    (new_dir / name).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(file, new_dir / name)
  (new_dir / 'source_list.txt').write_text(''.join(f'{name} {file.resolve()}\n' for name, file in copy_dict.items()))
  # synthesis searches the copy again, and must find the same files in the same order
  copied = SourceList([new_dir / 'src'], [new_dir / 'include']).reachable_file_list(args.top)
  original_list = [copy_dict[x.relative_to(new_dir)] for x in copied]
  assert original_list == rtl_file_list, f'the copy in {new_dir} is read differently from the originals'
  if rtl_dir.exists():
    shutil.rmtree(rtl_dir)
  new_dir.rename(rtl_dir)
  print(f'{len(rtl_file_list)} source and {len(copy_dict) - len(rtl_file_list)} include files are copied: {rtl_dir}')


def read_clock_period(sdc_file: Path) -> float:
  period_list = re.findall(r'create_clock\b[^\n]*-period\s+([\d.]+)', sdc_file.read_text())
  assert period_list, f'{sdc_file} has no create_clock'
  return min(float(x) for x in period_list)


# the clocks that synthesis aims at, faster than the real ones to leave room for the wires
def scale_clock_period(sdc: str, percent: float) -> str:
  return re.sub(r'(create_clock\b[^\n]*-period\s+)([\d.]+)', lambda x: f'{x.group(1)}{float(x.group(2)) * percent / 100:.3f}', sdc)


# ABC fails on 3-dimensional tables (e.g. power by input slew x output load x other input slew):
# it maps by timing and area, so it reads the libraries without their power
def abc_liberty_list(pdk: PdkConfig, output_dir: Path) -> list:
  result = []
  for path in pdk.liberty_list:
    text = path.read_text(errors='replace')
    if 'index_3' in text:
      new_path = output_dir / f'abc_{path.name}'
      new_path.write_text(remove_group(text, 'internal_power'))
      path = new_path
    result.append(path)
  return result


# stage 1, for both tools: RTL -> word-level netlist, in which each memory size gets a macro of its own
def elaborate(args, pdk: PdkConfig, output_dir: Path):
  source = SourceList(args.source, args.include)
  rtl_file_list = source.reachable_file_list(args.top)
  file_list = output_dir / 'rtl.f'
  option_list = [f'-I {x}' for x in source.include_list] + [f'-D {x}' for x in args.define or []]
  file_list.write_text('\n'.join(option_list + [str(x) for x in rtl_file_list]) + '\n')

  blackbox_arg = ' '.join(f'--blackboxed-module {x}' for x in args.memory_module or [])
  hierarchy_arg = '' if args.flatten and not args.keep_module and not args.keep else '--best-effort-hierarchy'
  elaborated_json = output_dir / 'elaborated.json'
  # RTL may instantiate cells of the PDK (hwlib_pdk): they are declared here, but defined in stage 2
  script = [f'read_liberty -overwrite -setattr liberty_cell -lib {x}' for x in pdk.liberty_list]
  script += [f'read_slang --extern-modules --ignore-initial --ignore-assertions {hierarchy_arg} {blackbox_arg} --top {args.top} -f {file_list}',
             'proc', 'delete =A:liberty_cell', f'write_json {elaborated_json}']
  run_yosys(args, script, output_dir, 'elaborate')
  memory_dict = split_memory(args, elaborated_json)
  module_list = keep_hierarchy(args, elaborated_json)
  return elaborated_json, memory_dict, module_list


# the nets of -keep must survive the optimization of yosys
def keep_net_script(args) -> list:
  script = [f'select -assert-min 1 w:{x}\nsetattr -set keep 1 w:{x}' for x in args.keep or []]
  return script + (['select -clear'] if args.keep else [])


# stage 2 by yosys: word-level netlist -> cells of the PDK
def synthesize_by_yosys(args, pdk: PdkConfig, output_dir: Path):
  liberty_arg = ' '.join(f'-liberty {x}' for x in pdk.liberty_list)
  abc_liberty_arg = ' '.join(f'-liberty {x}' for x in abc_liberty_list(pdk, output_dir))
  dont_use_arg = ' '.join(f'-dont_use {x}' for x in pdk.dont_use)
  period_ps = read_clock_period(Path(args.sdc)) * 1000 * args.period_percent / 100
  abc_constr = output_dir / 'abc.constr'
  abc_constr.write_text(f'set_driving_cell {pdk.driving_cell}\nset_load {pdk.output_load_ff} [all_outputs]\n')

  elaborated_json, memory_dict, module_list = elaborate(args, pdk, output_dir)
  json_file = output_dir / 'mapped.json'
  script = [f'read_liberty -overwrite -setattr liberty_cell -lib {x}' for x in pdk.liberty_list]
  script += [f'read_json {elaborated_json}', f'hierarchy -check -top {args.top}']
  script += keep_net_script(args)
  script += [
             # -nofsm: the state encoding of RTL is kept, and fsm_extract of yosys 0.72 crashes on black boxes
             f'synth -nofsm -run begin:check -top {args.top}' + (' -flatten' if args.flatten else ''),
             'opt -purge']
  script += [f'techmap -map {x}' for x in pdk.techmap_list]
  script += [f'dfflibmap {dont_use_arg} {liberty_arg}',
             'opt',
             'setundef -zero',
             f'abc {abc_liberty_arg} {dont_use_arg} -D {period_ps:.0f} -constr {abc_constr}',
             f'hilomap -singleton -hicell {" ".join(pdk.tie_high)} -locell {" ".join(pdk.tie_low)}',
             'opt_clean -purge',
             'check -mapped',
             f'write_json {json_file}']
  run_yosys(args, script, output_dir, 'synthesize')
  for path in output_dir.glob('abc_*.lib'):
    path.unlink()
  elaborated_json.unlink()
  write_result(args, pdk, output_dir, json_file, memory_dict, module_list)


# for both tools: the netlist of mapped.json -> <top>.v, area.rpt, the models of the cells and memories
def write_result(args, pdk: PdkConfig, output_dir: Path, json_file: Path, memory_dict: dict, module_list: list):
  finish_netlist(args, output_dir, json_file, memory_dict, module_list)

  script = [f'read_liberty -overwrite -lib {x}' for x in pdk.liberty_list + [output_dir / 'memory.lib']]
  script += [f'read_json {output_dir / "renamed.json"}',
             f'hierarchy -check -top {args.top}',
             f'write_verilog -noattr -noexpr -nodec {output_dir / args.top}.v',
             f'tee -o {output_dir}/area.rpt stat -top {args.top} ' + ' '.join(f'-liberty {x}' for x in pdk.liberty_list + [output_dir / 'memory.lib'])]
  run_yosys(args, script, output_dir, 'write_netlist')
  json_file.unlink()
  (output_dir / 'renamed.json').unlink()
  generate_cell_model(pdk.liberty_list, output_dir / 'cells.v')


def run_dc(args, script: list, log_file: Path):
  script_file = log_file.with_suffix('.tcl')
  script_file.write_text('\n'.join(script + ['exit']) + '\n')
  run_tool([args.dc, '-f', script_file], log_file)
  # dc_shell goes on after an error in a script
  error_list = [x for x in log_file.read_text(errors='replace').splitlines() if x.startswith('Error')]
  if error_list:
    print('\n'.join(error_list[:20]))
    sys.exit(f'[FAIL] {args.dc}: see {log_file}')


# name and capacitance unit (in fF) of a Liberty file, from its header
def liberty_header(path: Path):
  with open(path, errors='replace') as f:
    text = f.read(1 << 18)
  name = re.search(r'\blibrary\s*\(\s*"?([\w.-]+)', text).group(1)
  unit = re.search(r'capacitive_load_unit\s*\(\s*([\d.]+)\s*,\s*"?(\w+)', text)
  scale = float(unit.group(1)) * {'ff': 1, 'pf': 1e3}[unit.group(2).lower()] if unit else 1.0
  return name, scale


# DC reads compiled libraries: <pdk>/<name>/db/<liberty>.db, compiled again when the Liberty file is newer
def liberty_db_list(args, pdk: PdkConfig, output_dir: Path) -> list:
  db_dir = pdk.path / 'db'
  db_list = [db_dir / f'{x.name}.db' for x in pdk.liberty_list]
  todo = [(x, y) for x, y in zip(pdk.liberty_list, db_list) if not y.is_file() or y.stat().st_mtime < x.stat().st_mtime]
  if todo:
    db_dir.mkdir(exist_ok=True)
    script = ['enable_write_lib_mode']  # write_lib in dc_shell, without lc_shell
    for liberty, db in todo:
      script += [f'read_lib {liberty}', f'write_lib {liberty_header(liberty)[0]} -format db -output {db}']
    print(f'compiling {len(todo)} libraries for DC: {db_dir}')
    run_dc(args, script, output_dir / 'dc_compile_lib.log')
  return db_list


# DC reads the design as Verilog, in which modules have plain names: <rtl module>__m<index>
def dc_module_name_dict(design: dict, top: str) -> dict:
  result = {}
  for name, module in design['modules'].items():
    if name == top or 'blackbox' in module['attributes']:
      continue
    result[name] = re.sub(r'\W+', '_', rtl_module_name(name)).strip('_') + f'__m{len(result)}'
  return result


def rename_module(design: dict, name_dict: dict):
  design['modules'] = {name_dict.get(k, k): v for k, v in design['modules'].items()}
  for module in design['modules'].values():
    for cell in module['cells'].values():
      cell['type'] = name_dict.get(cell['type'], cell['type'])


# stage 2 by DC: word-level netlist -> cells of the PDK
def synthesize_by_dc(args, pdk: PdkConfig, output_dir: Path):
  dc_dir = output_dir / 'dc'
  if dc_dir.exists():
    shutil.rmtree(dc_dir)
  dc_dir.mkdir()
  db_list = liberty_db_list(args, pdk, output_dir)
  elaborated_json, memory_dict, module_list = elaborate(args, pdk, output_dir)

  # the design for DC, flattened by yosys as it would do (ungroup of DC does not keep -keep_module)
  design = json.loads(elaborated_json.read_text())
  module_dict = design['modules']
  cell_type_set = {c['type'] for m in module_dict.values() for c in m['cells'].values()}
  instantiated_cell_list = sorted(x for x in cell_type_set if not x.startswith('$') and x not in module_dict)  # by hwlib_pdk
  name_dict = dc_module_name_dict(design, args.top)
  rename_module(design, name_dict)
  dc_json = dc_dir / 'design.json'
  dc_json.write_text(json.dumps(design))
  script = [f'read_liberty -overwrite -setattr liberty_cell -lib {x}' for x in pdk.liberty_list]
  script += [f'read_json {dc_json}', f'hierarchy -check -top {args.top}']
  script += ['flatten -noscopeinfo' if args.flatten else '', 'delete =A:liberty_cell',
             f'write_verilog -noattr {dc_dir / "design.v"}']
  run_yosys(args, script, dc_dir, 'write_design')
  dc_json.unlink()

  cap_scale = liberty_header(pdk.liberty_list[0])[1]
  script = [f'set_app_var target_library {{{" ".join(str(x) for x in db_list)}}}',
            'set_app_var link_library [concat * $target_library]',
            f'read_verilog -rtl {dc_dir / "design.v"}',
            f'current_design {args.top}',
            'link']  # memories stay unresolved: black boxes
  script += [f'set c [get_lib_cells -quiet */{x}]; if {{[sizeof_collection $c]}} {{ set_dont_use $c }}' for x in pdk.dont_use]
  script += [f'set_dont_touch [get_cells -quiet -hierarchical -filter "ref_name=={x}"]' for x in instantiated_cell_list]
  script += [f'set_dont_touch [get_nets -quiet -hierarchical {x}]' for x in args.keep or []]
  dc_sdc = dc_dir / 'target.sdc'
  dc_sdc.write_text(scale_clock_period(Path(args.sdc).read_text(), args.period_percent))
  script += [f'read_sdc {dc_sdc}',
             f'set_driving_cell -lib_cell {pdk.driving_cell} [all_inputs]',
             f'set_load {float(pdk.output_load_ff) / cap_scale:.6g} [all_outputs]',
             # the hierarchy is that of yosys: kept, not optimized across, as the power is reported per module
             'compile_ultra -no_autoungroup -no_boundary_optimization',
             'change_names -rules verilog -hierarchy',
             f'write -format verilog -hierarchy -output {dc_dir / "netlist.v"}',
             f'report_qor > {dc_dir / "qor.rpt"}',
             f'report_area -hierarchy > {dc_dir / "area.rpt"}',
             f'report_timing -max_paths 10 > {dc_dir / "timing.rpt"}']
  run_dc(args, script, dc_dir / 'dc.log')

  # back to yosys: tie cells, and the names of the modules
  memory_lib = dc_dir / 'memory.lib'
  memory_lib.write_text(generate_liberty(memory_dict))
  json_file = output_dir / 'mapped.json'
  script = [f'read_liberty -overwrite -setattr liberty_cell -lib {x}' for x in pdk.liberty_list]
  script += [f'read_liberty -lib {memory_lib}', f'read_verilog {dc_dir / "netlist.v"}', f'hierarchy -check -top {args.top}']
  # modules that DC added (e.g. DesignWare) go into their parents
  script += [f'setattr -mod -set keep_hierarchy 1 {x}*' for x in name_dict.values()]
  script += ['flatten -noscopeinfo']
  script += keep_net_script(args)
  script += [f'hilomap -singleton -hicell {" ".join(pdk.tie_high)} -locell {" ".join(pdk.tie_low)}',
             'opt_clean -purge',
             'check -mapped',
             f'write_json {json_file}']
  run_yosys(args, script, dc_dir, 'read_netlist')
  memory_lib.unlink()

  # DC names a copy of a module <name>_<index>: <rtl module>$dc<index>, the same module for finish_netlist
  original_dict = {v: k for k, v in name_dict.items()}
  design = json.loads(json_file.read_text())
  back_dict = {}
  for name in design['modules']:
    m = re.fullmatch(r'(.*__m\d+)(?:_(\d+))?', name)
    if m and m.group(1) in original_dict:
      back_dict[name] = original_dict[m.group(1)] + (f'$dc{m.group(2)}' if m.group(2) else '')
  rename_module(design, back_dict)
  json_file.write_text(json.dumps(design))
  elaborated_json.unlink()
  write_result(args, pdk, output_dir, json_file, memory_dict, module_list)

# black boxes of different sizes share one module definition in yosys: give each size its own
def split_memory(args, json_file: Path) -> dict:
  design = json.loads(json_file.read_text())
  module_dict = design['modules']
  memory_dict = {}
  for module in list(module_dict.values()):
    for cell in module['cells'].values():
      cell_type = cell['type']
      if cell_type not in (args.memory_module or []):
        continue
      parameter = {k: parse_parameter(v) for k, v in cell['parameters'].items()}
      port = {k: (cell['port_directions'][k], len(v)) for k, v in cell['connections'].items() if v}
      new_type = memory_cell_name(cell_type, parameter)
      memory = memory_dict.setdefault(new_type, {'module': cell_type, 'parameter': parameter, 'port': port, 'count': 0})
      assert memory['parameter'] == parameter and memory['port'] == port, f'{new_type}: parameters or ports differ'
      memory['count'] += 1
      cell['type'] = new_type
      cell['parameters'] = {}
  for name in args.memory_module or []:
    module_dict.pop(name, None)
  for name, memory in memory_dict.items():
    index = 2
    port_dict = {}
    for port, (direction, width) in memory['port'].items():
      port_dict[port] = {'direction': direction, 'bits': list(range(index, index+width))}
      index += width
    module_dict[name] = {'attributes': {'blackbox': '1'.zfill(32)}, 'ports': port_dict, 'cells': {},
                         'netnames': {k: {'hide_name': 0, 'bits': v['bits'], 'attributes': {}} for k, v in port_dict.items()}}
  json_file.write_text(json.dumps(design))
  return memory_dict


# slang names a module <module>$<path of the instance>
def rtl_module_name(name: str) -> str:
  return name.split('$')[0] or name


# not flattened: -keep_module, and the blocks right below the top with a net of -keep, which the testbench
# refers to by its path (<top>.<block>.<net>); returns all RTL modules of the design
def keep_hierarchy(args, json_file: Path) -> list:
  design = json.loads(json_file.read_text())
  name_dict = {k: rtl_module_name(k) for k, v in design['modules'].items() if 'blackbox' not in v['attributes']}
  for keep in args.keep_module or []:
    key_list = [k for k, v in name_dict.items() if v == keep]
    assert key_list, f'module {keep} is NOT in {args.top}'
    for key in key_list:
      design['modules'][key]['attributes']['keep_hierarchy'] = '1'.zfill(32)
  for cell in design['modules'][args.top]['cells'].values():
    module = design['modules'].get(cell['type'])
    if module and any(x in module['netnames'] for x in args.keep or []):
      module['attributes']['keep_hierarchy'] = '1'.zfill(32)
  if args.keep_module or args.keep:
    json_file.write_text(json.dumps(design))
  return sorted(set(name_dict.values()) - {args.top})


# RTL module -> its instances in the netlist
def find_instance(top: str, module_dict: dict, rtl_name_dict: dict) -> dict:
  result = {}
  todo = [('', top)]
  while todo:
    path, module = todo.pop()
    for name, cell in module_dict[module]['cells'].items():
      if cell['type'] in module_dict:
        result.setdefault(rtl_name_dict[cell['type']], []).append(path + name)
        todo.append((f'{path}{name}/', cell['type']))
  return {k: sorted(result[k]) for k in sorted(result)}


# "\\i_gen[0].i_cell " -> "i_gen_0_i_cell": simulators and OpenSTA write and read escaped names in different ways
def remove_escaped_name(module: dict):
  used_set = {x for key in ('ports', 'cells', 'netnames') for x in module[key] if re.fullmatch(r'\w+', x)}
  for key in ('cells', 'netnames'):
    result = {}
    for name, value in module[key].items():
      if not name.startswith('$') and not re.fullmatch(r'\w+', name):
        base = re.sub(r'\W+', '_', name).strip('_')
        name = base
        index = 0
        while name in used_set:
          index += 1
          name = f'{base}_{index}'
        used_set.add(name)
      result[name] = value
    module[key] = result


# give each module a name of its own:
# the RTL modules outside the netlist are simulated together with it
def finish_netlist(args, output_dir: Path, json_file: Path, memory_dict: dict, module_list: list):
  design = json.loads(json_file.read_text())
  module_dict = design['modules']
  is_library = lambda x: 'blackbox' in x['attributes'] or 'liberty_cell' in x['attributes']

  name_dict = {}
  for name, module in module_dict.items():
    if name == args.top or is_library(module):
      name_dict[name] = name
      continue
    new_name = f'{args.top}__' + re.sub(r'\W+', '_', name).strip('_')
    index = 0
    while new_name in name_dict.values():
      index += 1
      new_name = f'{new_name}_{index}'
    name_dict[name] = new_name

  num_leftover = {}
  for name, module in module_dict.items():
    if is_library(module):
      continue
    for cell in module['cells'].values():
      cell_type = cell['type']
      if cell_type.startswith('$'):
        num_leftover[cell_type] = num_leftover.get(cell_type, 0) + 1
      else:
        assert cell_type in name_dict, f'{cell_type} is NOT defined'
        cell['type'] = name_dict[cell_type]
  assert not num_leftover, f'NOT mapped to the PDK: {num_leftover}'

  (output_dir / 'memory.lib').write_text(generate_liberty(memory_dict))
  (output_dir / 'memory.v').write_text(generate_verilog(memory_dict))
  report = ['memories are NOT measured: they have no area, no power and no delay',
            f'{"memory":<44}{"count":>6}{"depth":>8}{"width":>8}']
  for name, x in memory_dict.items():
    report.append(f'{name:<44}{x["count"]:>6}{x["parameter"]["DEPTH"]:>8}{x["parameter"]["WIDTH"]:>8}')
  (output_dir / 'memory.rpt').write_text('\n'.join(report) + '\n')

  for module in module_dict.values():
    if not is_library(module):
      remove_escaped_name(module)
  design['modules'] = {name_dict[k]: v for k, v in module_dict.items() if not is_library(v)}
  (output_dir / 'renamed.json').write_text(json.dumps(design))
  instance_dict = find_instance(args.top, design['modules'], {name_dict[k]: rtl_module_name(k) for k in module_dict})
  info = {'flatten': args.flatten, 'period_percent': args.period_percent, 'keep_module': args.keep_module or [], 'module': module_list, 'instance': instance_dict}
  (output_dir / 'synthesis.json').write_text(json.dumps(info, indent=1) + '\n')


def report(args, output_dir: Path):
  text = (output_dir / 'area.rpt').read_text()
  print(text[text.rfind('=== design hierarchy ==='):].rstrip())
  print()
  print((output_dir / 'memory.rpt').read_text().rstrip())
  print(f'\nnetlist: {output_dir / args.top}.v')


if __name__ == '__main__':
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument('-operation', '-op', default='synthesize', choices=('copy', 'synthesize', 'report'))
  parser.add_argument('-tool', default='yosys', choices=('yosys', 'dc'), help='tool that maps the design to the cells')
  parser.add_argument('-yosys', default='yosys', help='yosys command')
  parser.add_argument('-dc', default='dc_shell', help='dc_shell command, for -tool dc')
  parser.add_argument('-pdk', required=True, help='PDK name')
  parser.add_argument('-pdk_dir', required=True, help='directory of PDKs')
  parser.add_argument('-top', required=True, help='top module name')
  parser.add_argument('-source', '-s', nargs='*', default=[], help='source file or directory, the first definition of a module wins')
  parser.add_argument('-include', '-i', nargs='*', default=[], help='include directory')
  parser.add_argument('-define', nargs='*', help='define')
  parser.add_argument('-sdc', help='clock definition')
  parser.add_argument('-memory_module', nargs='*', help='module to be kept as a memory macro')
  parser.add_argument('-keep', nargs='*', help='net that must survive the optimization, with the block that has it')
  parser.add_argument('-keep_module', nargs='*', help='module that --flatten leaves, to measure its power')
  parser.add_argument('-period_percent', type=float, default=100, help='clock period to synthesize for, in %% of the real one (default: 100)')
  parser.add_argument('-output', '-o', required=True, help='output directory')
  parser.add_argument('--flatten', action='store_true', help='flatten the hierarchy: better result, but no power per module except -keep_module')
  args = parser.parse_args()
  if not 0 < args.period_percent <= 100:
    parser.error(f'-period_percent must be above 0 and at most 100: {args.period_percent}')

  output_dir = Path(args.output).resolve()
  if args.operation == 'copy':
    output_dir.mkdir(parents=True, exist_ok=True)
    copy_rtl(args, output_dir)
  else:
    if args.operation == 'synthesize':
      output_dir.mkdir(parents=True, exist_ok=True)
      synthesize = {'yosys': synthesize_by_yosys, 'dc': synthesize_by_dc}[args.tool]
      synthesize(args, PdkConfig(args.pdk, args.pdk_dir), output_dir)
    report(args, output_dir)
