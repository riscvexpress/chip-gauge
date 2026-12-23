"""Minimal Liberty reader: enough for cell functions and for the scalar data of memory macros."""

import re

_TOKEN = re.compile(r'\s+|\\\n|/\*.*?\*/|//[^\n]*|(?P<str>"(?:[^"\\]|\\.)*")|(?P<sym>[(){}:;,])|(?P<word>[^\s(){}:;,"]+)', re.S)


class Group:
  def __init__(self, name: str, arg_list: list):
    self.name = name
    self.arg_list = arg_list
    self.attr = {}          # simple attribute: name -> value
    self.complex_list = []  # complex attribute: (name, [value, ...])
    self.group_list = []

  def groups(self, name: str):
    return [x for x in self.group_list if x.name == name]

  def group(self, name: str):
    result = self.groups(name)
    return result[0] if result else None

  def walk(self, name: str):
    for x in self.group_list:
      if x.name == name:
        yield x
      yield from x.walk(name)

  def complex_attr(self, name: str):
    return [arg_list for x, arg_list in self.complex_list if x == name]


def _tokenize(text: str):
  result = []
  for m in _TOKEN.finditer(text):
    if m.lastgroup == 'str':
      result.append(('v', re.sub(r'\\\s*\n', '', m.group('str')[1:-1])))
    elif m.lastgroup == 'sym':
      result.append(('s', m.group('sym')))
    elif m.lastgroup == 'word':
      result.append(('v', m.group('word')))
  return result


def read_liberty(path) -> Group:
  token_list = _tokenize(path.read_text(errors='replace'))
  root = Group('root', [])
  stack = [root]
  i = 0
  num = len(token_list)
  while i < num:
    kind, value = token_list[i]
    if kind == 's':
      if value == '}':
        stack.pop()
      i += 1
      continue
    name = value
    if i+1 < num and token_list[i+1] == ('s', ':'):
      i += 2
      value_list = []
      while token_list[i][0] == 'v':
        value_list.append(token_list[i][1])
        i += 1
        if i < num and token_list[i] != ('s', ';') and i+1 < num and token_list[i+1][0] == 's' and token_list[i+1][1] in ':(':
          break  # the ';' is missing at the end of the line
      stack[-1].attr[name] = ' '.join(value_list)
    elif i+1 < num and token_list[i+1] == ('s', '('):
      i += 2
      arg_list = []
      while token_list[i] != ('s', ')'):
        if token_list[i][0] == 'v':
          arg_list.append(token_list[i][1])
        i += 1
      i += 1
      if i < num and token_list[i] == ('s', '{'):
        group = Group(name, arg_list)
        stack[-1].group_list.append(group)
        stack.append(group)
        i += 1
      else:
        stack[-1].complex_list.append((name, arg_list))
    else:
      i += 1
  assert len(stack) == 1, f'{path}: unbalanced braces'
  return root.group('library')


# the text without the groups of a name, e.g. internal_power
def remove_group(text: str, name: str) -> str:
  result = []
  pos = 0
  for m in re.finditer(r'\b' + name + r'\s*\([^)]*\)\s*\{', text):
    if m.start() < pos:
      continue  # inside a group removed already
    depth = 1
    i = m.end()
    while depth:
      close = text.index('}', i)
      open_ = text.find('{', i, close)
      i = (open_ if open_ >= 0 else close) + 1
      depth += 1 if open_ >= 0 else -1
    result.append(text[pos:m.start()])
    pos = i
  return ''.join(result) + text[pos:]


# postfix NOT: A' -> (~A), (A+B)' -> (~(A+B))
def _postfix_not_to_prefix(text: str) -> str:
  while "'" in text:
    i = text.index("'")
    j = i - 1
    while j >= 0 and text[j] == ' ':
      j -= 1
    if j >= 0 and text[j] == ')':
      depth = 0
      while j >= 0:
        depth += {')': 1, '(': -1}.get(text[j], 0)
        if depth == 0:
          break
        j -= 1
    else:
      while j > 0 and re.match(r'[\w\[\]]', text[j-1]):
        j -= 1
    assert j >= 0, f"postfix ' without an operand: {text}"
    text = text[:j] + '(~' + text[j:i].rstrip() + ')' + text[i+1:]
  return text


def liberty_function_to_verilog(function: str) -> str:
  text = _postfix_not_to_prefix(function)
  text = text.replace('*', '&').replace('+', '|').replace('!', '~')
  text = re.sub(r'(?<=[\w)\]])\s+(?=[\w(~])', ' & ', text)  # a space is AND
  return re.sub(r'(?<![\w\[])([01])(?![\w\]])', r"1'b\1", text)  # not a bus index such as D[0]
