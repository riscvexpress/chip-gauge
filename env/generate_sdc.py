import argparse
from pathlib import Path

from xml.etree.ElementTree import *

# Clocks and resets of <platform>_RTL, the part of a platform that is synthesized for a PDK.
# PLLs and RAMs are outside of it, so its clocks are the outputs of PLLs.

JTAG_CLK_PORT = 'pjtag_rtck'
JTAG_CLK_HZ = 10*1000*1000

# values of the chips made before (28nm to 130nm), for what an ideal clock lacks: jitter and skew, and the slope of its edge
SETUP_UNCERTAINTY = 0.03  # of the period
CLOCK_TRANSITION_NS = 0.15

# Resets are not timed: they are fixed at their inactive values. They have thousands of loads and no buffers,
# since their trees are made in P&R. A false path is not enough: it would leave their slow slews in the gates
# that they drive, and OpenSTA ignores a false path through a pin of a hierarchical block.
INACTIVE_RESET_LIST = [
  (1, 'get_ports', ['external_rstnn', 'pjtag_rtrstnn']),
  (1, 'get_pins', ['platform_controller/global_rstnn', 'platform_controller/rstnn_seqeunce[*]']),
  (0, 'get_pins', ['platform_controller/global_rstpp', 'platform_controller/rstpp_seqeunce[*]'])]

def get_clock_list(imp_dependent_xml:Path):
  clock_list = []
  for dec_ip in parse(str(imp_dependent_xml)).getroot().iter('dec_ip'):
    library_name = dec_ip.find('library_name').text
    if not library_name.startswith('clock_pll_'):
      continue
    pll_index = int(library_name.split('_')[-1])
    for define in dec_ip.find('clock_info').iter('define'):
      name = define.find('name').text
      value = define.find('value').text
      clock_list.append((name, f'i_pll{pll_index}_{name}', int(value)))
  assert clock_list, f'{imp_dependent_xml} has no PLL'
  clock_list.append((JTAG_CLK_PORT, JTAG_CLK_PORT, JTAG_CLK_HZ))
  return clock_list

def generate_sdc(clock_list):
  line_list = []
  for name, port, hz in clock_list:
    line_list.append(f'create_clock -name {name} -period {1e9/hz:.3f} [get_ports {port}]')
    line_list.append(f'set_clock_uncertainty -setup {SETUP_UNCERTAINTY*1e9/hz:.3f} [get_clocks {name}]')
    line_list.append(f'set_clock_transition {CLOCK_TRANSITION_NS} [get_clocks {name}]')
  line_list.append('set_clock_groups -asynchronous ' + ' '.join(f'-group {name}' for name, _, _ in clock_list))
  for value, command, name_list in INACTIVE_RESET_LIST:
    line_list.append(f'set_case_analysis {value} [{command} {{{" ".join(name_list)}}}]')
  return '\n'.join(line_list) + '\n'

if __name__ == '__main__':
  parser = argparse.ArgumentParser(description='SDC Generator')
  parser.add_argument('-input', '-i', help='imp_dependent.xml')
  parser.add_argument('-output', '-o', help='output file')
  args = parser.parse_args()

  assert args.input
  assert args.output
  output_file = Path(args.output)
  output_file.parent.mkdir(parents=True, exist_ok=True)
  output_file.write_text(generate_sdc(get_clock_list(Path(args.input))), encoding='utf8')
