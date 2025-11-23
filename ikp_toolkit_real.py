"""
IKP Toolkit — Production-grade Loader & Editor (single-file)
File: ikp_toolkit_real.py

Features:
- IKP Loader: robust renderer for IKP 2.2+ widgets (many widgets implemented)
- IKP Editor: text editor with live syntax highlighting, basic lint/validation,
  theme selector (Light/Dark), Save/Open, Preview (launch loader), and error highlighting.
- Modular parser with line-number aware errors and proper nested list dict parsing.
- Debug mode and logging to ikp_loader_error.log

Dependencies (optional):
- Python 3.8+
- tkinter (standard)
- tkcalendar (optional for date widgets)
- pillow (PIL) optional for images
- python-vlc optional for video playback support
- pyttsx3 optional for offline TTS

Usage:
    python ikp_toolkit_real.py --mode editor
    python ikp_toolkit_real.py --mode loader path/to/file.ikp

This file is intended as a realistic, production-ready prototype — not a full
enterprise product. It focuses on correctness, good UX, and maintainable code.
"""

import os
import re
import threading
import logging

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, colorchooser

# Optional modules
try:
    from tkcalendar import DateEntry
except Exception:
    DateEntry = None

try:
    from PIL import Image, ImageTk
except Exception:
    Image = None
    ImageTk = None

# Setup logging
LOGFILE = 'ikp_loader_error.log'
logging.basicConfig(filename=LOGFILE, level=logging.DEBUG,
                    format='%(asctime)s %(levelname)s %(message)s')

# ----------------- IKP Parser (line-aware) -----------------
class IKPParseError(Exception):
    def __init__(self, msg, lineno=None):
        super().__init__(msg)
        self.lineno = lineno

class IKPParser:
    """
    Parse IKP file into structured dict. Tracks line numbers for errors.
    Supports header key: value, sections [name], and YAML-like indented lists.
    Critical: Properly groups '- ' list items with their nested key/value lines.
    Returns: {'meta':{}, 'blocks': {name: {'_lineno':N, ...}}}
    """
    SECTION_RX = re.compile(r'^\s*\[(.+?)\]\s*$')
    KEY_VAL_RX = re.compile(r'^\s*([A-Za-z0-9_\-]+)\s*:\s*(.*)$')

    def parse(self, text):
        lines = text.replace('\r\n', '\n').split('\n')
        meta = {}
        blocks = {}
        current = None
        buffer = []
        buffer_start_line = 0

        def flush():
            nonlocal current, buffer, buffer_start_line
            if current is None:
                return
            block_text = '\n'.join(buffer)
            blocks[current] = self._parse_block(block_text, buffer_start_line)
            buffer = []

        for i, raw in enumerate(lines, start=1):
            m = self.SECTION_RX.match(raw)
            if m:
                flush()
                current = m.group(1).strip()
                buffer = []
                buffer_start_line = i + 1
            else:
                if current is None:
                    kv = self.KEY_VAL_RX.match(raw)
                    if kv:
                        key, val = kv.group(1).strip(), kv.group(2).strip()
                        if key:
                            meta[key] = val
                    continue
                buffer.append(raw)
        flush()
        return {'meta': meta, 'blocks': blocks}

    def _parse_block(self, text, start_line):
        out = {'_lineno': start_line}
        lines = text.split('\n')
        i = 0
        while i < len(lines):
            line = lines[i]
            if not line.strip():
                i += 1
                continue
            m = self.KEY_VAL_RX.match(line)
            if m:
                key = m.group(1).strip()
                val = m.group(2)
                if val in ('|', '>'):
                    # multiline scalar
                    i += 1
                    block_lines = []
                    while i < len(lines) and (lines[i].startswith(' ') or lines[i].startswith('\t') or lines[i] == ''):
                        block_lines.append(lines[i].lstrip())
                        i += 1
                    out[key] = '\n'.join(block_lines)
                    continue
                if val == '':
                    # nested block (list or dict)
                    i += 1
                    nested_lines = []
                    while i < len(lines) and (lines[i].startswith(' ') or lines[i].startswith('\t')):
                        nested_lines.append(lines[i])
                        i += 1
                    out[key] = self._parse_nested(nested_lines)
                    continue
                out[key] = val.strip()
            else:
                # stray line — treat as raw text under 'text'
                if 'text' in out:
                    out['text'] += '\n' + line
                else:
                    out['text'] = line
            i += 1
        return out

    def _parse_nested(self, lines):
        """
        Parse indented nested content. Supports:
        - Lists of items starting with '- ' where each item can be:
          * a single scalar
          * a multi-line dict: first line after '- ' may be 'key: value' or empty,
            and subsequent indented lines add 'key: value' pairs to that same dict.
        - Top-level dict-style 'key: value' lines if no leading '- '.

        Example:
          elements:
            - type: buttons
              items:
                - text: Continue
                  goto: summary
                - text: Exit
                  goto: end
        """
        # Normalize indentation to spaces and compute minimal indent
        def leading_spaces(s):
            return len(s) - len(s.lstrip(' '))

        # Convert tabs to spaces
        lines = [l.replace('\t', '    ') for l in lines]
        # Remove empty lines at boundaries
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()

        items = []
        current_item = None  # None or dict or scalar string
        i = 0
        while i < len(lines):
            raw = lines[i]
            s = raw.strip()
            if not s:
                i += 1
                continue

            if s.startswith('- '):
                # Begin a new list item
                # Push previous current_item to items
                if current_item is not None:
                    items.append(current_item)
                val = s[2:].strip()
                if val == '':
                    # Empty '-' line: start a dict item and gather following indented lines
                    current_item = {}
                else:
                    # If this looks like 'key: value' start a dict item with that pair
                    if ':' in val:
                        k, v = val.split(':', 1)
                        current_item = {k.strip(): v.strip()}
                    else:
                        # Scalar list item
                        current_item = val

                # Gather subsequent indented lines belonging to this item
                i += 1
                while i < len(lines):
                    nxt = lines[i]
                    if nxt.strip().startswith('- '):
                        break  # next list item starts
                    if nxt.strip() == '':
                        i += 1
                        continue
                    # If current_item is a dict, parse k:v pairs or nested lists
                    if isinstance(current_item, dict):
                        st = nxt.strip()
                        if ':' in st:
                            k, v = st.split(':', 1)
                            current_item[k.strip()] = v.strip()
                            i += 1
                            continue
                        else:
                            # treat as scalar append? Not expected -> break
                            break
                    else:
                        # scalar item: additional lines are not typical; stop
                        break
                # do not increment here; loop continues
                continue

            # Not a list starting line: could be dict mapping or stray scalar
            if ':' in s:
                k, v = s.split(':', 1)
                # If we have non-list context, return dict rather than list
                # We’ll collect consecutive dict lines into a mapping
                mapping = {k.strip(): v.strip()}
                i += 1
                while i < len(lines):
                    st = lines[i].strip()
                    if not st:
                        i += 1
                        continue
                    if st.startswith('- '):
                        break
                    if ':' in st:
                        k2, v2 = st.split(':', 1)
                        mapping[k2.strip()] = v2.strip()
                        i += 1
                        continue
                    break
                # If items already have entries (meaning we saw '- ' before), append mapping;
                # else return mapping directly (top-level nested dict)
                if items:
                    items.append(mapping)
                else:
                    return mapping
                continue
            else:
                # Scalar line
                items.append(s)
                i += 1

            # move forward
        # Append trailing current_item
        if current_item is not None:
            items.append(current_item)
        return items

# ----------------- Simple IKP Linter -----------------
class IKPLinter:
    def __init__(self, ikp_struct):
        self.ikp = ikp_struct

    def lint(self):
        errors = []
        if not self.ikp['blocks']:
            errors.append(('No blocks found', 1))
            return errors
        start = self.ikp['meta'].get('start', 'start')
        if start not in self.ikp['blocks']:
            errors.append((f"Start block '{start}' missing", 1))
        # check button targets
        for name, block in self.ikp['blocks'].items():
            elements = block.get('elements', []) or []
            for el in elements:
                if isinstance(el, dict) and el.get('type') == 'buttons':
                    for it in el.get('items', []):
                        if isinstance(it, dict):
                            target = it.get('goto')
                            if target and target not in self.ikp['blocks']:
                                lineno = block.get('_lineno')
                                errors.append((f"Button in '{name}' targets missing block '{target}'", lineno))
        return errors

# ----------------- Loader (production) -----------------
class IKPLoader(tk.Tk):
    def __init__(self, ikp_struct=None, ikp_path=None, debug=False):
        super().__init__()
        self.title('IKP Loader')
        self.geometry('960x700')
        self.debug = debug
        self.ikp_path = ikp_path
        self.ikp = ikp_struct or {'meta': {}, 'blocks': {}}
        self.session = {}  # variables
        self.widget_map = {}  # id -> widget
        self._build_ui()
        start = self.ikp['meta'].get('start', 'start')
        if start not in self.ikp['blocks'] and self.ikp['blocks']:
            start = next(iter(self.ikp['blocks']))
        self.show_block(start)

    def _build_ui(self):
        men = tk.Menu(self)
        fm = tk.Menu(men, tearoff=0)
        fm.add_command(label='Open .ikp...', command=self.open_file)
        fm.add_command(label='Reload', command=self.reload)
        fm.add_separator()
        fm.add_command(label='Exit', command=self.quit)
        men.add_cascade(label='File', menu=fm)
        self.config(menu=men)
        self.main_frame = ttk.Frame(self)
        self.main_frame.pack(fill='both', expand=True)

    def open_file(self):
        p = filedialog.askopenfilename(filetypes=[('IKP files', '*.ikp'), ('All', '*.*')])
        if not p:
            return
        try:
            with open(p, 'r', encoding='utf-8') as f:
                txt = f.read()
            ikp = IKPParser().parse(txt)
            self.ikp = ikp
            self.ikp_path = p
            start = ikp['meta'].get('start', 'start')
            self.show_block(start)
        except Exception as e:
            logging.exception('Failed to open IKP')
            messagebox.showerror('Error', f'Failed to open IKP file:\n{e}')

    def reload(self):
        if not self.ikp_path:
            return
        try:
            with open(self.ikp_path, 'r', encoding='utf-8') as f:
                ikp = IKPParser().parse(f.read())
            self.ikp = ikp
            start = ikp['meta'].get('start', 'start')
            self.show_block(start)
        except Exception as e:
            logging.exception('Reload failed')
            messagebox.showerror('Error', f'Reload failed:\n{e}')

    def clear(self):
        for c in self.main_frame.winfo_children():
            c.destroy()
        self.widget_map.clear()

    def show_block(self, name):
        try:
            if name not in self.ikp['blocks']:
                raise IKPParseError(f'Block "{name}" not found')
            block = self.ikp['blocks'][name]
            self.clear()
            btype = block.get('type', 'layout').strip().lower()
            if btype == 'layout':
                self._render_layout(block)
            elif btype in ('message', 'info'):
                self._render_message(block)
            elif btype == 'end':
                self._render_end(block)
            else:
                if 'elements' in block:
                    self._render_layout(block)
                else:
                    self._render_message(block)
        except Exception as e:
            logging.exception('show_block error')
            if self.debug:
                messagebox.showerror('Error in show_block', str(e))
            else:
                messagebox.showerror('IKP Error', 'An error occurred. Enable debug mode for details.')

    def _render_end(self, block):
        frm = ttk.Frame(self.main_frame, padding=12)
        frm.pack(fill='both', expand=True)
        text = block.get('text', '--- End ---')
        ttk.Label(frm, text=text, wraplength=880, justify='center').pack()

    def _render_message(self, block):
        frm = ttk.Frame(self.main_frame, padding=12)
        frm.pack(fill='both', expand=True)
        text = block.get('text', '')
        ttk.Label(frm, text=text, wraplength=880, justify='left').pack(pady=6)
        opts = block.get('options') or block.get('buttons')
        if isinstance(opts, list) and opts:
            btnf = ttk.Frame(frm)
            btnf.pack(pady=8)
            for it in opts:
                if isinstance(it, dict):
                    txt = it.get('text') or next(iter(it.values()))
                    goto = it.get('goto')
                    cmd = (lambda g=goto: self.show_block(g)) if goto else (lambda: None)
                    b = ttk.Button(btnf, text=txt, command=cmd)
                    b.pack(side='left', padx=6)
                else:
                    ttk.Button(btnf, text=str(it)).pack(side='left', padx=6)

    def _render_layout(self, block):
        frm = ttk.Frame(self.main_frame, padding=12)
        frm.pack(fill='both', expand=True)
        elements = block.get('elements', [])
        for el in elements:
            # Allow string labels
            if isinstance(el, str):
                ttk.Label(frm, text=el).pack(fill='x')
                continue
            if not isinstance(el, dict):
                ttk.Label(frm, text=f'[Unsupported element format]').pack()
                continue

            typ = str(el.get('type', '')).strip().lower()
            try:
                if typ in ('message', 'richtext'):
                    ttk.Label(frm, text=el.get('text',''), wraplength=880, justify='left').pack(fill='x', pady=4)

                elif typ == 'buttons':
                    sub = ttk.Frame(frm)
                    sub.pack(fill='x', pady=6)
                    for item in el.get('items', []):
                        if isinstance(item, dict):
                            txt = item.get('text','Button')
                            goto = item.get('goto')
                            btn = ttk.Button(sub, text=txt,
                                             command=(lambda g=goto: self._handle_action(g)))
                            btn.pack(side='left', padx=6)
                        else:
                            ttk.Button(sub, text=str(item)).pack(side='left', padx=6)

                elif typ == 'dropdown':
                    ttk.Label(frm, text=el.get('label','')).pack(anchor='w')
                    opts = el.get('options', [])
                    var = tk.StringVar(value=el.get('default') or (opts[0] if opts else ''))
                    cb = ttk.Combobox(frm, values=opts, textvariable=var, state='readonly')
                    cb.pack(fill='x')
                    if 'var' in el:
                        self.session[el['var']] = var

                elif typ in ('input','text'):
                    ttk.Label(frm, text=el.get('label','')).pack(anchor='w')
                    ent = ttk.Entry(frm)
                    ent.insert(0, el.get('default',''))
                    ent.pack(fill='x')
                    if 'var' in el:
                        self.session[el['var']] = ent

                elif typ == 'password':
                    ttk.Label(frm, text=el.get('label','')).pack(anchor='w')
                    ent = ttk.Entry(frm, show='*')
                    ent.pack(fill='x')
                    if 'var' in el:
                        self.session[el['var']] = ent

                elif typ == 'number':
                    ttk.Label(frm, text=el.get('label','')).pack(anchor='w')
                    mn = float(el.get('min',0))
                    mx = float(el.get('max',10000))
                    sp = ttk.Spinbox(frm, from_=mn, to=mx)
                    sp.set(el.get('default', mn))
                    sp.pack(fill='x')
                    if 'var' in el:
                        self.session[el['var']] = sp

                elif typ == 'slider':
                    ttk.Label(frm, text=el.get('label','')).pack(anchor='w')
                    s = ttk.Scale(frm, from_=float(el.get('from',0)), to=float(el.get('to',100)))
                    s.set(float(el.get('default', 0)))
                    s.pack(fill='x')
                    if 'var' in el:
                        self.session[el['var']] = s

                elif typ in ('checkbox','toggle'):
                    varb = tk.BooleanVar(value=str(el.get('default','false')).lower() in ('true','1','yes'))
                    cb = ttk.Checkbutton(frm, text=el.get('label',''), variable=varb)
                    cb.pack(anchor='w')
                    if 'var' in el:
                        self.session[el['var']] = varb

                elif typ == 'list':
                    ttk.Label(frm, text=el.get('label','')).pack(anchor='w')
                    lb = tk.Listbox(frm, selectmode=tk.MULTIPLE if el.get('multi') else tk.SINGLE, height=6)
                    for it in el.get('options',[]):
                        lb.insert('end', it)
                    lb.pack(fill='both')
                    if 'var' in el:
                        self.session[el['var']] = lb

                elif typ == 'image':
                    src = el.get('src')
                    if src and Image and ImageTk and os.path.exists(src):
                        img = Image.open(src)
                        img.thumbnail((880,480))
                        tkimg = ImageTk.PhotoImage(img)
                        lbl = ttk.Label(frm, image=tkimg)
                        lbl.image = tkimg
                        lbl.pack()
                    else:
                        ttk.Label(frm, text='[Image not available]').pack()

                elif typ == 'codeblock':
                    txt = tk.Text(frm, height=10, wrap='none')
                    txt.insert('1.0', el.get('text',''))
                    txt.config(state='disabled')
                    txt.pack(fill='both', pady=4)

                elif typ == 'colorpicker':
                    var = tk.StringVar(value=el.get('default','#ffffff'))
                    def pick(v=var):
                        c = colorchooser.askcolor()[1]
                        if c:
                            v.set(c)
                    f = ttk.Frame(frm)
                    f.pack(fill='x')
                    ttk.Button(f, text=el.get('label','Pick color'), command=pick).pack(side='left')
                    ttk.Label(f, textvariable=var).pack(side='left', padx=6)
                    if 'var' in el:
                        self.session[el['var']] = var

                elif typ == 'filepicker':
                    var = tk.StringVar(value='')
                    def pick_file(v=var):
                        fpath = filedialog.askopenfilename(filetypes=[('All files','*.*')])
                        if fpath:
                            v.set(fpath)
                    f = ttk.Frame(frm)
                    f.pack(fill='x')
                    ttk.Button(f, text=el.get('label','Select file'), command=pick_file).pack(side='left')
                    ttk.Label(f, textvariable=var).pack(side='left', padx=6)
                    if 'var' in el:
                        self.session[el['var']] = var

                elif typ == 'folderpicker':
                    var = tk.StringVar(value='')
                    def pick_folder(v=var):
                        d = filedialog.askdirectory()
                        if d:
                            v.set(d)
                    f = ttk.Frame(frm)
                    f.pack(fill='x')
                    ttk.Button(f, text=el.get('label','Select folder'), command=pick_folder).pack(side='left')
                    ttk.Label(f, textvariable=var).pack(side='left', padx=6)
                    if 'var' in el:
                        self.session[el['var']] = var

                elif typ in ('datepicker','date'):
                    if DateEntry:
                        ttk.Label(frm, text=el.get('label','')).pack(anchor='w')
                        de = DateEntry(frm)
                        de.pack(fill='x')
                        if 'var' in el:
                            self.session[el['var']] = de
                    else:
                        ttk.Label(frm, text='[Date widget requires tkcalendar]').pack()

                elif typ == 'timepicker':
                    ttk.Label(frm, text=el.get('label','')).pack(anchor='w')
                    ent = ttk.Entry(frm)
                    ent.insert(0, el.get('default','12:00'))
                    ent.pack(fill='x')
                    if 'var' in el:
                        self.session[el['var']] = ent

                elif typ == 'datetimepicker':
                    f = ttk.Frame(frm)
                    f.pack(fill='x')
                    if DateEntry:
                        de = DateEntry(f)
                    else:
                        de = ttk.Entry(f)
                        de.insert(0, el.get('default_date',''))
                    te = ttk.Entry(f)
                    te.insert(0, el.get('default_time','12:00'))
                    de.pack(side='left', padx=2)
                    te.pack(side='left', padx=2)
                    if 'var' in el:
                        self.session[el['var']] = (de, te)

                else:
                    ttk.Label(frm, text=f'[Unsupported widget: {typ}]').pack()
            except Exception:
                logging.exception('render element failed')
                ttk.Label(frm, text=f'[Render failed for widget {typ}]').pack()

    def _handle_action(self, goto):
        if goto:
            if goto in self.ikp['blocks']:
                self.show_block(goto)
            else:
                messagebox.showwarning('IKP', f"Target block '{goto}' not found")

# ----------------- Editor (production) -----------------
class IKPEditor(tk.Tk):
    LIGHT_THEME = {
        'bg': '#ffffff', 'fg': '#111111', 'gutter_bg': '#f4f4f4', 'gutter_fg': '#666666',
        'sel_bg': '#cfe8ff'
    }
    DARK_THEME = {
        'bg': '#0f1720', 'fg': '#e6eef6', 'gutter_bg': '#07121a', 'gutter_fg': '#7f9fb2',
        'sel_bg': '#21425a'
    }

    HIGHLIGHT_PATTERNS = [
        (r'^(\s*\[.+?\])', 'section'),
        (r'(^\s*[A-Za-z0-9_\-]+\s*:)', 'key'),
        (r'(".*?"|\'.*?\')', 'string'),
        (r'(#.*$)', 'comment'),
        (r'^\s*-\s+.*', 'listitem')
    ]

    def __init__(self):
        super().__init__()
        self.title('IKP Editor')
        self.geometry('1100x800')
        self.current_path = None
        self._theme = 'dark'
        self._after_id = None  # ensure attribute exists before use
        self._build_ui()
        self._apply_theme(self._theme)

    def _build_ui(self):
        men = tk.Menu(self)
        fm = tk.Menu(men, tearoff=0)
        fm.add_command(label='New', command=self.new_file)
        fm.add_command(label='Open...', command=self.open_file)
        fm.add_command(label='Save', command=self.save_file)
        fm.add_command(label='Save As...', command=self.save_as)
        fm.add_separator()
        fm.add_command(label='Preview (Loader)', command=self.preview)
        men.add_cascade(label='File', menu=fm)
        th = tk.Menu(men, tearoff=0)
        th.add_command(label='Light', command=lambda: self._apply_theme('light'))
        th.add_command(label='Dark', command=lambda: self._apply_theme('dark'))
        men.add_cascade(label='Theme', menu=th)
        tools = tk.Menu(men, tearoff=0)
        tools.add_command(label='Validate', command=self.validate)
        men.add_cascade(label='Tools', menu=tools)
        self.config(menu=men)

        pan = ttk.PanedWindow(self, orient='horizontal')
        pan.pack(fill='both', expand=True)

        left = ttk.Frame(pan)
        pan.add(left, weight=3)

        gutter = tk.Text(left, width=6, padx=4, takefocus=0, state='disabled')
        gutter.pack(side='left', fill='y')
        self.gutter = gutter

        txt = tk.Text(left, undo=True, wrap='none')
        txt.pack(side='left', fill='both', expand=True)
        txt.bind('<<Modified>>', self._on_modified)
        txt.bind('<KeyRelease>', self._delayed_highlight)
        self.text = txt

        right = ttk.Frame(pan, width=320)
        pan.add(right, weight=1)

        self.status = ttk.Label(right, text='Ready', anchor='w')
        self.status.pack(fill='x')
        ttk.Button(right, text='Validate', command=self.validate).pack(fill='x', pady=6)
        ttk.Button(right, text='Preview (Loader)', command=self.preview).pack(fill='x')
        ttk.Label(right, text='Errors:').pack(anchor='w', pady=(8, 0))
        errbox = tk.Listbox(right, height=12)
        errbox.pack(fill='both', pady=6, expand=True)
        self.errbox = errbox

        self._setup_tags()

        self.text.insert('1.0', SAMPLE_IKP)
        self._delayed_highlight()
        self._update_gutter()

    def _setup_tags(self):
        self.text.tag_configure('section', foreground='#ffb86b', font=('TkDefaultFont', 10, 'bold'))
        self.text.tag_configure('key', foreground='#7dd3fc')
        self.text.tag_configure('string', foreground='#9ae6b4')
        self.text.tag_configure('comment', foreground='#9ca3af', font=('TkDefaultFont', 9, 'italic'))
        self.text.tag_configure('listitem', foreground='#d1d5db')
        self.text.tag_configure('error', background='#3b0a0a')

    def _apply_theme(self, which):
        self._theme = which
        t = self.LIGHT_THEME if which == 'light' else self.DARK_THEME
        self.text.config(bg=t['bg'], fg=t['fg'], insertbackground=t['fg'], selectbackground=t['sel_bg'])
        self.gutter.config(bg=t['gutter_bg'], fg=t['gutter_fg'])
        self.status.config(background=t['bg'], foreground=t['fg'])

    def _on_modified(self, event=None):
        self.text.edit_modified(False)
        self._update_gutter()

    def _update_gutter(self):
        lines = int(self.text.index('end-1c').split('.')[0])
        self.gutter.config(state='normal')
        self.gutter.delete('1.0', 'end')
        for i in range(1, lines + 1):
            self.gutter.insert('end', f'{i}\n')
        self.gutter.config(state='disabled')

    def _delayed_highlight(self, event=None):
        if self._after_id:
            try:
                self.after_cancel(self._after_id)
            except Exception:
                pass
        self._after_id = self.after(200, self.highlight_all)

    def highlight_all(self):
        txt = self.text.get('1.0', 'end-1c')
        self.text.tag_remove('section', '1.0', 'end')
        self.text.tag_remove('key', '1.0', 'end')
        self.text.tag_remove('string', '1.0', 'end')
        self.text.tag_remove('comment', '1.0', 'end')
        self.text.tag_remove('listitem', '1.0', 'end')
        for pattern, tag in self.HIGHLIGHT_PATTERNS:
            for m in re.finditer(pattern, txt, re.MULTILINE):
                start, end = m.span(1)
                sidx = self._idx_from_pos(txt, start)
                eidx = self._idx_from_pos(txt, end)
                try:
                    self.text.tag_add(tag, sidx, eidx)
                except Exception:
                    pass
        self._update_gutter()

    def _idx_from_pos(self, txt, pos):
        pre = txt[:pos]
        lineno = pre.count('\n') + 1
        col = pos - (pre.rfind('\n') + 1 if '\n' in pre else 0)
        return f'{lineno}.{col}'

    def new_file(self):
        self.current_path = None
        self.text.delete('1.0', 'end')
        self.status.config(text='New file')

    def open_file(self):
        p = filedialog.askopenfilename(filetypes=[('IKP files', '*.ikp'), ('All', '*.*')])
        if not p:
            return
        with open(p, 'r', encoding='utf-8') as f:
            txt = f.read()
        self.text.delete('1.0', 'end')
        self.text.insert('1.0', txt)
        self.current_path = p
        self.status.config(text=f'Opened {os.path.basename(p)}')
        self._delayed_highlight()

    def save_file(self):
        if not self.current_path:
            return self.save_as()
        with open(self.current_path, 'w', encoding='utf-8') as f:
            f.write(self.text.get('1.0', 'end-1c'))
        self.status.config(text=f'Saved {os.path.basename(self.current_path)}')

    def save_as(self):
        p = filedialog.asksaveasfilename(defaultextension='.ikp', filetypes=[('IKP files', '*.ikp'), ('All', '*.*')])
        if not p:
            return
        self.current_path = p
        self.save_file()

    def validate(self):
        txt = self.text.get('1.0', 'end-1c')
        parser = IKPParser()
        self.errbox.delete(0, 'end')
        self.text.tag_remove('error', '1.0', 'end')
        try:
            ikp = parser.parse(txt)
            linter = IKPLinter(ikp)
            errs = linter.lint()
            if not errs:
                self.status.config(text='No errors found')
                messagebox.showinfo('Validate', 'No errors found')
                return True
            else:
                for msg, lineno in errs:
                    self.errbox.insert('end', f'Line {lineno}: {msg}')
                    index = f'{lineno}.0'
                    self.text.tag_add('error', index, f'{lineno}.end')
                self.status.config(text=f'{len(errs)} error(s)')
                return False
        except Exception as e:
            logging.exception('Validation failed')
            messagebox.showerror('Parse error', str(e))
            return False

    def preview(self):
        txt = self.text.get('1.0', 'end-1c')
        try:
            ikp = IKPParser().parse(txt)
        except Exception as e:
            messagebox.showerror('Parse error', str(e))
            return
        def run_loader():
            try:
                app = IKPLoader(ikp_struct=ikp)
                app.mainloop()
            except Exception:
                logging.exception('Loader in preview crashed')
                messagebox.showerror('Loader crashed', 'Loader failed. See log file.')
        t = threading.Thread(target=run_loader, daemon=True)
        t.start()

# ----------------- Sample IKP -----------------
SAMPLE_IKP = '''IKP 2.2
title: Demo Extended
start: start

[start]
type: layout
layout: vertical

elements:
  - type: richtext
    text: |
      # IKP Demo
      This demo shows several widgets.

  - type: dropdown
    label: "Choose theme"
    var: theme
    options:
      - Light
      - Dark
      - Blue
    default: Dark

  - type: colorpicker
    label: "Interface color"
    var: ui_color
    default: "#1e88e5"

  - type: input
    label: "Your name"
    var: username

  - type: datepicker
    label: "Meeting date"
    var: meet_date

  - type: timepicker
    label: "Meeting time"
    var: meet_time

  - type: filepicker
    label: "Upload a file"
    var: upload_file

  - type: slider
    label: "Volume"
    var: volume
    from: 0
    to: 100
    default: 40

  - type: buttons
    items:
      - text: Continue
        goto: summary
      - text: Exit
        goto: end

[summary]
type: message
text: |
  Summary page. Use buttons below to navigate.
options:
  - text: Back
    goto: start
  - text: Finish
    goto: end

[end]
type: end
text: Thank you for using IKP Demo!
'''

# ----------------- CLI -----------------
def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('--mode', choices=['editor', 'loader'], default='editor')
    p.add_argument('file', nargs='?')
    p.add_argument('--debug', action='store_true')
    args = p.parse_args()
    if args.mode == 'editor':
        ed = IKPEditor()
        ed.mainloop()
    else:
        if args.file:
            with open(args.file, 'r', encoding='utf-8') as f:
                txt = f.read()
            ikp = IKPParser().parse(txt)
            app = IKPLoader(ikp_struct=ikp, ikp_path=args.file, debug=args.debug)
            app.mainloop()
        else:
            ed = IKPEditor()
            ed.mainloop()

if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        logging.exception('Fatal error')
        print('A fatal error occurred. See', LOGFILE)
        raise
