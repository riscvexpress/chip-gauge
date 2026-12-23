"""GUI that writes the JSON file of "make power", see power_config.py."""

import argparse
import re
import sys
from pathlib import Path

import power_config

try:
  from PySide6 import QtCore, QtWidgets
except ImportError:
  print('[ERROR] PySide6 is NOT installed: run "make install_gui" at RVX_RELEASE_HOME, or write the JSON file by hand')
  sys.exit(1)

START_LIST = ('application start', 'time 0, including the reset', 'signal becomes 1')
FILE_FILTER = 'Power settings (*.json)'
END_LIST = ('application end', 'signal becomes 1')


# RTL modules to choose from: those of the last synthesis, or before it those of the RTL copy
def read_module_list(syn_info: str) -> list:
  if not syn_info:
    return []
  info_file = Path(syn_info)
  module_list = power_config.load(info_file)['module'] if info_file.is_file() else []
  if not module_list:
    for file in (info_file.parent / 'rtl' / 'src').glob('*'):
      module_list += re.findall(r'^\s*module\s+(\w+)', file.read_text(errors='ignore'), re.M)
  return sorted(set(module_list), key=str.lower)


def to_number(text: str):
  try:
    return int(text)
  except ValueError:
    try:
      return float(text)
    except ValueError:
      return text  # refused by power_config.check


class PowerConfigGui(QtWidgets.QMainWindow):
  def __init__(self, path: Path, app_list: list, module_list: list = (), syn_top: str = ''):
    super().__init__()
    self.path = path
    self.app_list = app_list
    self.syn_top = syn_top  # shown for an empty "top", which means the same
    self.module_list = [syn_top] + [x for x in module_list if x != syn_top]
    self.build_ui()
    self.reload()
    self.resize(720, self.sizeHint().height())

  def add_line(self, form, label: str, placeholder: str, help_text: str):
    edit = QtWidgets.QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setToolTip(help_text)
    form.addRow(label, edit)
    return edit

  def add_combo(self, form, label: str, item_list):
    combo = QtWidgets.QComboBox()
    combo.addItems(item_list)
    form.addRow(label, combo)
    return combo

  def build_ui(self):
    widget = QtWidgets.QWidget()
    self.setCentralWidget(widget)
    layout = QtWidgets.QVBoxLayout(widget)

    box = QtWidgets.QGroupBox('Synthesis (a change needs "make syn_gate JSON=<this file>" and "make power")')
    form = QtWidgets.QFormLayout(box)
    self.flatten_check = QtWidgets.QCheckBox('Flatten the hierarchy, except of the module to measure')
    self.flatten_check.setToolTip('flatten')
    form.addRow(self.flatten_check)
    self.period_edit = self.add_line(form, 'Target clock period (%)', '100', 'period_percent: synthesize for a shorter period than the real one, to leave room for the wires')
    layout.addWidget(box)

    box = QtWidgets.QGroupBox('Simulation (a change needs "make power")')
    form = QtWidgets.QFormLayout(box)
    self.app_combo = self.add_combo(form, 'Application', self.app_list)
    self.mode_combo = self.add_combo(form, 'Build mode', power_config.BUILD_MODE_LIST)
    self.start_combo = self.add_combo(form, 'Start', START_LIST)
    self.start_edit = self.add_line(form, 'Start signal', 'e.g. <PLATFORM>_SIM.i_platform.i_rtl.<signal>', 'start')
    self.delay_edit = self.add_line(form, 'Delay after the start (ns)', '0', 'start_delay_ns')
    self.end_combo = self.add_combo(form, 'End', END_LIST)
    self.end_edit = self.add_line(form, 'End signal', 'e.g. <PLATFORM>_SIM.i_platform.i_rtl.<signal>', 'end')
    self.duration_edit = self.add_line(form, 'Longest duration (ns)', 'no limit', 'duration_ns: ends here if the end above has not come')
    layout.addWidget(box)

    box = QtWidgets.QGroupBox('Report (for a change "make analyze_power" is enough)')
    form = QtWidgets.QFormLayout(box)
    self.top_combo = self.add_combo(form, 'Module to measure', self.module_list)
    self.top_combo.setEditable(True)
    self.top_combo.lineEdit().setPlaceholderText('all')
    self.top_combo.setToolTip('top: name of an RTL module; the first one of the list is everything that is synthesized')
    self.depth_edit = self.add_line(form, 'Depth of the hierarchy', '1', 'depth: 0 for the total only, or all')
    self.percent_edit = self.add_line(form, 'Hide modules below (%)', '0', 'min_percent: of the total power')
    self.command_edit = QtWidgets.QPlainTextEdit()
    self.command_edit.setPlaceholderText('one per line, e.g. set_load 0.05 [all_outputs]')
    self.command_edit.setToolTip('sta_command: run before the analysis')
    self.command_edit.setMaximumHeight(90)
    form.addRow('OpenSTA commands', self.command_edit)
    layout.addWidget(box)

    button_layout = QtWidgets.QHBoxLayout()
    button_layout.addStretch(1)
    for text, func in (('Defaults', self.set_default), ('Open', self.open), ('Save', self.save), ('Save As', self.save_as), ('Close', self.close)):
      button = QtWidgets.QPushButton(text)
      button.clicked.connect(lambda checked=False, func=func: func())
      button_layout.addWidget(button)
    layout.addLayout(button_layout)
    layout.addStretch(1)
    self.start_combo.currentIndexChanged.connect(self.update_enabled)
    self.end_combo.currentIndexChanged.connect(self.update_enabled)

  def update_enabled(self):
    self.start_edit.setEnabled(self.start_combo.currentIndex() == 2)
    self.end_edit.setEnabled(self.end_combo.currentIndex() == 1)

  # an application or a mode that does not exist is shown, and refused when it is saved
  @staticmethod
  def select(combo, text: str):
    if combo.findText(text) < 0:
      combo.addItem(text)
    combo.setCurrentText(text)

  def set(self, config: dict):
    c = {**power_config.DEFAULT, **config}
    if c['app'] or self.app_list:
      self.select(self.app_combo, str(c['app'] or self.app_list[0]))
    self.flatten_check.setChecked(c['flatten'] is True)
    self.period_edit.setText(str(c['period_percent']))
    self.top_combo.setCurrentText(str(c['top'] or self.syn_top))
    self.select(self.mode_combo, str(c['build_mode']))
    is_named = c['start'] in (power_config.APP_START, power_config.TIME_0)
    self.start_combo.setCurrentIndex((power_config.APP_START, power_config.TIME_0).index(c['start']) if is_named else 2)
    self.start_edit.setText('' if is_named else str(c['start']))
    self.end_combo.setCurrentIndex(0 if c['end'] == power_config.APP_END else 1)
    self.end_edit.setText('' if c['end'] == power_config.APP_END else str(c['end']))
    self.duration_edit.setText('' if c['duration_ns'] is None else str(c['duration_ns']))
    self.delay_edit.setText(str(c['start_delay_ns']))
    self.depth_edit.setText(str(c['depth']))
    self.percent_edit.setText(str(c['min_percent']))
    self.command_edit.setPlainText('\n'.join(str(x) for x in c['sta_command']))
    self.update_enabled()

  def update_title(self):
    self.setWindowTitle(f'{self.path.name} - Power settings - {self.path.parent.name}')

  def set_default(self):
    self.set({'app': self.app_combo.currentText()})

  def get(self) -> dict:
    number = lambda edit, default: to_number(edit.text().strip()) if edit.text().strip() else default
    start = (power_config.APP_START, power_config.TIME_0, self.start_edit.text().strip())[self.start_combo.currentIndex()]
    end = (power_config.APP_END, self.end_edit.text().strip())[self.end_combo.currentIndex()]
    return {'app': self.app_combo.currentText(), 'flatten': self.flatten_check.isChecked(),
            'period_percent': number(self.period_edit, 100), 'build_mode': self.mode_combo.currentText(),
            'start': start, 'start_delay_ns': number(self.delay_edit, 0), 'end': end, 'duration_ns': number(self.duration_edit, None),
            'top': self.top_combo.currentText().strip(), 'depth': number(self.depth_edit, 1), 'min_percent': number(self.percent_edit, 0),
            'sta_command': [x for x in self.command_edit.toPlainText().splitlines() if x.strip()]}

  def reload(self):
    self.update_title()
    config, message = {}, f'{self.path} (new)'
    if self.path.is_file():
      message = str(self.path)
      try:
        config = power_config.load(self.path)
        unknown = [x for x in config if x not in power_config.DEFAULT]
        if unknown:
          QtWidgets.QMessageBox.warning(self, 'Unknown items', f'{" ".join(unknown)} of {self.path.name} will be lost when it is saved')
        self.set(config)
      except (ValueError, TypeError) as error:
        QtWidgets.QMessageBox.critical(self, 'Not read', f'{self.path}\n{error}\n\nThe defaults are shown.')
        self.set({})
    else:
      self.set({})
    self.saved = self.get()
    self.statusBar().showMessage(message)

  def save(self) -> bool:
    error_list = power_config.check(self.get(), self.app_list)
    if not error_list:
      try:
        power_config.save(self.path, self.get())
      except OSError as error:
        error_list = [str(error)]
    if error_list:
      QtWidgets.QMessageBox.critical(self, 'Not saved', '\n'.join(error_list))
      return False
    self.saved = self.get()
    self.statusBar().showMessage(f'saved {self.path}')
    return True

  def save_as(self) -> bool:
    name, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Save As', str(self.path), FILE_FILTER)
    if not name:
      return False
    old_path = self.path
    self.path = Path(name) if name.endswith('.json') else Path(name + '.json')
    if not self.save():
      self.path = old_path
      return False
    self.update_title()
    return True

  def open(self):
    if not self.confirm():
      return
    name, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Open', str(self.path.parent), FILE_FILTER)
    if name:
      self.path = Path(name)
      self.reload()

  # False if the changes are neither saved nor given up
  def confirm(self) -> bool:
    if self.get() == self.saved:
      return True
    button = QtWidgets.QMessageBox
    answer = button.question(self, 'Not saved', f'Save the changes to {self.path.name}?', button.Save | button.Discard | button.Cancel)
    return answer == button.Discard or (answer == button.Save and self.save())

  def closeEvent(self, event):
    event.accept() if self.confirm() else event.ignore()


if __name__ == '__main__':
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument('-i', default='power_config.json', help='JSON file, which may not exist yet')
  parser.add_argument('-app', nargs='*', default=[], help='applications of the platform')
  parser.add_argument('-syn_info', help='synthesis.json, for the names of the modules')
  parser.add_argument('-syn_top', default='', help='top module of the netlist')
  parser.add_argument('-util', required=True, help='util directory of rvx_devkit')
  parser.add_argument('--detach', action='store_true', help='run in background')
  args = parser.parse_args()
  if not args.app:
    sys.exit('[ERROR] no application is given: the Makefile is old (run "make update_makefile"), or the platform has no application')
  sys.path.insert(0, args.util)
  from gui_util import detach, notify_ready  # noqa: E402

  if args.detach:
    if not detach([sys.executable, __file__, '-i', str(Path(args.i).resolve()), '-util', args.util, '-syn_info', args.syn_info or '', '-syn_top', args.syn_top, '-app'] + args.app, waits_ready=True):
      sys.exit('[ERROR] the power settings window failed to start; the JSON file can be written by hand')
  else:
    app = QtWidgets.QApplication(sys.argv[:1])
    window = PowerConfigGui(Path(args.i).resolve(), args.app, read_module_list(args.syn_info), args.syn_top)
    window.show()
    QtCore.QTimer.singleShot(0, notify_ready)
    sys.exit(app.exec())
