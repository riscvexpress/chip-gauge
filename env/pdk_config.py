"""What the scripts need to know about each PDK: <pdk_info> of imp_class/<name>/*.xml.

Files are relative to <pdk>/<name>, as downloaded by pdk_download.py (<access>public</access>), or copied by
pdk_copy.py (private). Lists are separated by spaces.
"""

import xml.etree.ElementTree as ET
from pathlib import Path

IMP_CLASS_PATH = Path(__file__).resolve().parents[1] / 'imp_class'

LIST_KEY = ('liberty', 'techmap', 'tie_high', 'tie_low', 'dont_use')
VALUE_KEY = ('driving_cell', 'output_load_ff')


def _read_imp_class(name: str):
  xml_list = sorted((IMP_CLASS_PATH / name).glob('*.xml'))
  assert len(xml_list) == 1, f'{IMP_CLASS_PATH / name} needs one XML file, but has {len(xml_list)}'
  return xml_list[0], [x for x in ET.parse(str(xml_list[0])).getroot().iter('imp_class') if x.findtext('name').strip() == name]


# public (open, downloaded) or private (under an NDA, copied); private without <access>
def read_access(name: str) -> str:
  _, imp_class_list = _read_imp_class(name)
  access = imp_class_list[0].findtext('access') if imp_class_list else None
  return (access or '').strip() or 'private'


def read_pdk_info(name: str) -> dict:
  xml_info, imp_class_list = _read_imp_class(name)
  info_xml = [x.find('pdk_info') for x in imp_class_list]
  assert len(info_xml) == 1 and info_xml[0] is not None, f'{xml_info} has no <pdk_info> of {name}'
  info = {x.tag: (x.text or '').split() for x in info_xml[0] if isinstance(x.tag, str)}
  missing = [x for x in LIST_KEY + VALUE_KEY if x not in info]
  assert not missing, f'{name} is NOT supported yet: <pdk_info> of {xml_info} lacks {" ".join(missing)}'
  unknown = [x for x in info if x not in LIST_KEY + VALUE_KEY]
  assert not unknown, f'unknown item in <pdk_info> of {xml_info}: {" ".join(unknown)}'
  for key in VALUE_KEY:
    assert len(info[key]) == 1, f'<{key}> of {xml_info} must have one value'
    info[key] = info[key][0]
  for key in ('tie_high', 'tie_low'):
    assert len(info[key]) == 2, f'<{key}> of {xml_info} must be a cell and its pin'
  return info


class PdkConfig:
  def __init__(self, name: str, pdk_dir: str):
    self.name = name
    self.info = read_pdk_info(name)
    self.path = Path(pdk_dir).resolve() / name
    assert self.path.is_dir(), f'{self.path} is NOT found: run "make {name}.{"install_pdk" if read_access(name) == "public" else "copy_pdk"}" in chip-gauge'

  def __getattr__(self, key):
    try:
      return self.__dict__['info'][key]
    except KeyError:
      raise AttributeError(key)

  @property
  def liberty_list(self):
    return [self.path / x for x in self.info['liberty']]

  @property
  def techmap_list(self):
    return [self.path / x for x in self.info['techmap']]
