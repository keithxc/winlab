"""Instant-opening cross-platform desktop launcher UI shell for winlab (Tkinter / Tk 9)."""
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import shutil
import threading
import time

from winlab import __version__
from winlab.gui import launch_gui_session, open_folder, shared_dir_path
from winlab.host import active_machines, host_arch, host_os
from winlab.session import baseline_paths
from winlab.ui_i18n import (
    detect_ui_lang,
    friendly_error_hint,
    localize_stage,
    steps_for_lang,
    tr,
)

BG = '#0F172A'
CARD = '#1E293B'
CARD_BORDER = '#334155'
TEXT = '#F8FAFC'
MUTED = '#94A3B8'
BLUE = '#3B82F6'
BLUE_HOVER = '#2563EB'
GREEN = '#10B981'
AMBER = '#F59E0B'
RED = '#EF4444'
BTN_BG = '#334155'
BTN_HOVER = '#475569'
LOG_BG = '#0B1120'

STAGE_TO_STEP = {
    'preflight': (0, 0.12),
    'prepare': (0, 0.24),
    'boot': (1, 0.36),
    'boot_wait': (1, 0.58),
    'connect': (2, 0.82),
    'running': (2, 0.94),
    'shutdown': (3, 0.97),
    'stopped': (4, 1.0),
}


def read_baseline_summary(lab_root):
    bp = baseline_paths(lab_root)
    if not bp['manifest'].is_file():
        return None
    try:
        m = json.loads(bp['manifest'].read_text(encoding='utf-8'))
        size_gib = round(m.get('baseline_size', 0) / (1024 ** 3), 1)
        arch = m.get('arch', host_arch()).upper()
        accel = 'HVF' if (host_os() == 'darwin' and arch == 'ARM64') else 'KVM'
        host_name = m.get('guest_hostname') or ('WIN11-ARM64' if arch == 'ARM64' else 'WIN11-X64')
        build = (m.get('windows_build') or 'Win11').split(' ')[0]
        user = m.get('guest_user', 'tmp')
        return f'{host_name} · {arch} {accel} · {build} · {user} · {size_gib} GiB'
    except Exception:
        return None


def _ui_font(size, weight='normal'):
    family = 'SF Pro Text' if host_os() == 'darwin' else 'Sans'
    return (family, size, weight)


def _mono_font(size):
    family = 'Menlo' if host_os() == 'darwin' else 'Monospace'
    return (family, size)


class _FlatButton:
    """Consistent dark-mode flat button widget across macOS Aqua and Linux X11."""

    def __init__(self, parent, text, command, *, bg=BTN_BG, hover=BTN_HOVER, fg=TEXT, padx=14, pady=7, bold=False):
        import tkinter as tk
        self._bg = bg
        self._hover = hover
        self._fg = fg
        self._cmd = command
        self._enabled = True
        self.frame = tk.Frame(parent, bg=bg, cursor='hand2')
        self.label = tk.Label(
            self.frame, text=text, bg=bg, fg=fg,
            font=_ui_font(12, 'bold' if bold else 'normal'),
            padx=padx, pady=pady, cursor='hand2',
        )
        self.label.pack(fill='both', expand=True)
        for widget in (self.frame, self.label):
            widget.bind('<Enter>', self._on_enter)
            widget.bind('<Leave>', self._on_leave)
            widget.bind('<Button-1>', self._on_click)

    def _on_enter(self, _evt):
        if self._enabled:
            self._paint(self._hover, self._fg)

    def _on_leave(self, _evt):
        self._paint(self._bg if self._enabled else '#1E293B', self._fg if self._enabled else '#64748B')

    def _on_click(self, _evt):
        if self._enabled and self._cmd:
            self._cmd()

    def _paint(self, bg, fg):
        self.frame.configure(bg=bg)
        self.label.configure(bg=bg, fg=fg)

    def configure(self, *, text=None, bg=None, hover=None, fg=None, enabled=None, command=None):
        if text is not None:
            self.label.configure(text=text)
        if bg is not None:
            self._bg = bg
        if hover is not None:
            self._hover = hover
        if fg is not None:
            self._fg = fg
        if command is not None:
            self._cmd = command
        if enabled is not None:
            self._enabled = enabled
            cur = 'hand2' if enabled else 'arrow'
            self.frame.configure(cursor=cur)
            self.label.configure(cursor=cur)
        self._paint(self._bg if self._enabled else '#1E293B', self._fg if self._enabled else '#64748B')


class WinLabLauncherUI:
    """Native Tkinter launcher shell with live boot stages, progress bar, logs, and controls."""

    def __init__(self, args, lab_root):
        import tkinter as tk
        self.tk = tk
        self.args = args
        self.lab_root = Path(lab_root)
        self.mode = args.mode
        self.lang = detect_ui_lang(getattr(args, 'lang', 'auto'))
        self.steps = steps_for_lang(self.lang)
        self.auto_start = bool(getattr(args, 'auto_start', False))
        self.events = queue.Queue()
        self.cancel_event = threading.Event()
        self._viewer_lock = threading.Lock()
        self._viewer_proc = None
        self._worker = None
        self._state = 'idle'
        self._active_step = -1
        self._failed_step = -1
        self._progress = 0.0
        self._indeterminate = False
        self._anim_pos = 0.0
        self._start_ts = None
        self._logs_open = False
        self._close_after_stop = False
        self._minimized_for_desktop = False

        self.root = tk.Tk(className='windows-vm-lab')
        self.root.title(self._t('title'))
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        self.root.protocol('WM_DELETE_WINDOW', self._on_window_close)

        self._build_layout()
        self._fit_window(center=True)
        self._bring_to_front()
        self._append_log(f'winlab {__version__} | root={self.lab_root}')
        self._refresh_baseline_banner()
        self.root.after(60, self._poll)
        if self.auto_start:
            self.root.after(120, self.start_vm)

    def _t(self, key):
        return tr(self.lang, key)

    def _fit_window(self, center=False):
        self.root.update_idletasks()
        w = max(580, self.root.winfo_reqwidth())
        h = self.root.winfo_reqheight()
        if center:
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            x = max(20, (sw - w) // 2)
            y = max(30, (sh - h) // 3)
            self.root.geometry(f'{w}x{h}+{x}+{y}')
        else:
            self.root.geometry(f'{w}x{h}')

    def _bring_to_front(self):
        try:
            self.root.lift()
            if host_os() == 'darwin':
                self.root.attributes('-topmost', True)
                self.root.after(220, lambda: self.root.attributes('-topmost', False))
        except Exception:
            pass

    def _build_layout(self):
        tk = self.tk
        outer = tk.Frame(self.root, bg=BG, padx=22, pady=18)
        outer.pack(fill='both', expand=True)

        hdr = tk.Frame(outer, bg=BG)
        hdr.pack(fill='x', pady=(0, 14))
        icon = tk.Canvas(hdr, width=38, height=38, bg=BG, highlightthickness=0)
        icon.pack(side='left', padx=(0, 12))
        icon.create_rectangle(2, 2, 17, 17, fill='#38BDF8', outline='')
        icon.create_rectangle(21, 2, 36, 17, fill='#60A5FA', outline='')
        icon.create_rectangle(2, 21, 17, 36, fill='#2563EB', outline='')
        icon.create_rectangle(21, 21, 36, 36, fill='#1D4ED8', outline='')

        title_box = tk.Frame(hdr, bg=BG)
        title_box.pack(side='left', fill='x', expand=True)
        tk.Label(title_box, text=self._t('title'), bg=BG, fg=TEXT, font=_ui_font(16, 'bold'), anchor='w').pack(fill='x')
        self.sub_lbl = tk.Label(title_box, text=self._t('loading_env'), bg=BG, fg=MUTED, font=_ui_font(11), anchor='w')
        self.sub_lbl.pack(fill='x')

        self.badge = tk.Label(hdr, text=self._t('badge_ready'), bg='#1E3A5F', fg='#93C5FD', font=_ui_font(11, 'bold'), padx=10, pady=4)
        self.badge.pack(side='right', anchor='n')

        mode_row = tk.Frame(outer, bg=BG)
        mode_row.pack(fill='x', pady=(0, 12))
        tk.Label(mode_row, text=self._t('mode_label'), bg=BG, fg=MUTED, font=_ui_font(11)).pack(side='left', padx=(0, 10))
        self.btn_dev = _FlatButton(mode_row, self._t('mode_dev'), lambda: self._set_mode('dev'), padx=11, pady=5)
        self.btn_dev.frame.pack(side='left', padx=(0, 8))
        self.btn_rel = _FlatButton(mode_row, self._t('mode_release'), lambda: self._set_mode('release'), padx=11, pady=5)
        self.btn_rel.frame.pack(side='left')
        self._paint_mode_buttons()

        card = tk.Frame(outer, bg=CARD, highlightbackground=CARD_BORDER, highlightthickness=1, padx=16, pady=14)
        card.pack(fill='x', pady=(0, 14))

        top_line = tk.Frame(card, bg=CARD)
        top_line.pack(fill='x')
        self.headline_lbl = tk.Label(top_line, text=self._t('idle_headline'), bg=CARD, fg=TEXT, font=_ui_font(13, 'bold'), anchor='w')
        self.headline_lbl.pack(side='left', fill='x', expand=True)
        self.timer_lbl = tk.Label(top_line, text='', bg=CARD, fg=MUTED, font=_mono_font(11))
        self.timer_lbl.pack(side='right', padx=(8, 0))

        self.detail_lbl = tk.Label(card, text=self._t('idle_detail'), bg=CARD, fg=MUTED, font=_ui_font(11), anchor='w', wraplength=500, justify='left')
        self.detail_lbl.pack(fill='x', pady=(4, 10))

        self.pbar = tk.Canvas(card, height=7, bg='#0F172A', highlightthickness=0)
        self.pbar.pack(fill='x', pady=(0, 12))

        self.step_rows = []
        for _, label in self.steps:
            row = tk.Frame(card, bg=CARD)
            row.pack(fill='x', pady=2)
            dot = tk.Label(row, text='○', bg=CARD, fg='#64748B', font=_ui_font(12, 'bold'), width=2)
            dot.pack(side='left')
            txt = tk.Label(row, text=label, bg=CARD, fg=MUTED, font=_ui_font(11), anchor='w')
            txt.pack(side='left', fill='x', expand=True)
            self.step_rows.append((dot, txt))

        actions = tk.Frame(outer, bg=BG)
        actions.pack(fill='x')
        self.primary_btn = _FlatButton(actions, self._t('btn_start'), self.on_primary, bg=BLUE, hover=BLUE_HOVER, padx=16, pady=8, bold=True)
        self.primary_btn.frame.pack(side='left', padx=(0, 14))

        self.log_btn = _FlatButton(actions, self._t('btn_logs_show'), self._toggle_logs, padx=11, pady=8)
        self.log_btn.frame.pack(side='right')
        self.reset_btn = _FlatButton(actions, self._t('btn_reset'), self._reset_dev, padx=11, pady=8)
        self.reset_btn.frame.pack(side='right', padx=(0, 8))
        self.share_btn = _FlatButton(actions, self._t('btn_share'), self._open_share, padx=11, pady=8)
        self.share_btn.frame.pack(side='right', padx=(0, 8))

        self.log_frame = tk.Frame(outer, bg=LOG_BG, highlightbackground=CARD_BORDER, highlightthickness=1, padx=8, pady=8)
        log_bar = tk.Frame(self.log_frame, bg=LOG_BG)
        log_bar.pack(fill='x', pady=(0, 6))
        tk.Label(log_bar, text=self._t('logs_header'), bg=LOG_BG, fg=MUTED, font=_ui_font(10, 'bold')).pack(side='left')
        self.copy_btn = _FlatButton(log_bar, self._t('btn_copy'), self._copy_logs, padx=8, pady=3)
        self.copy_btn.frame.pack(side='right')
        self.log_text = tk.Text(
            self.log_frame, height=9, bg=LOG_BG, fg='#CBD5E1', insertbackground=TEXT,
            font=_mono_font(10), relief='flat', wrap='word', state='disabled',
        )
        self.log_text.pack(fill='both', expand=True)

    def _refresh_baseline_banner(self):
        summary = read_baseline_summary(self.lab_root)
        if summary:
            self.sub_lbl.configure(text=summary, fg=MUTED)
        else:
            self.sub_lbl.configure(text=self._t('no_baseline'), fg=AMBER)

    def _paint_mode_buttons(self):
        locked = self._state in ('booting', 'running', 'stopping')
        dev_sel = self.mode == 'dev'
        self.btn_dev.configure(bg=BLUE if dev_sel else BTN_BG, hover=BLUE_HOVER if dev_sel else BTN_HOVER, enabled=not locked)
        self.btn_rel.configure(bg=BLUE if not dev_sel else BTN_BG, hover=BLUE_HOVER if not dev_sel else BTN_HOVER, enabled=not locked)

    def _set_mode(self, mode):
        if self._state in ('booting', 'running', 'stopping'):
            return
        self.mode = mode
        self.args.mode = mode
        self._paint_mode_buttons()
        self._append_log(f'mode -> {mode}')

    def _append_log(self, line):
        stamp = datetime.now().strftime('%H:%M:%S')
        self.log_text.configure(state='normal')
        self.log_text.insert('end', f'[{stamp}] {line}\n')
        self.log_text.see('end')
        self.log_text.configure(state='disabled')

    def _toggle_logs(self, force=None):
        want = (not self._logs_open) if force is None else bool(force)
        if want == self._logs_open:
            return
        self._logs_open = want
        if want:
            self.log_frame.pack(fill='both', expand=True, pady=(12, 0))
            self.log_btn.configure(text=self._t('btn_logs_hide'))
        else:
            self.log_frame.pack_forget()
            self.log_btn.configure(text=self._t('btn_logs_show'))
        self._fit_window(center=False)

    def _copy_logs(self):
        content = self.log_text.get('1.0', 'end').strip()
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.copy_btn.configure(text=self._t('btn_copied'))
        self.root.after(1500, lambda: self.copy_btn.configure(text=self._t('btn_copy')))

    def _open_share(self):
        try:
            path = shared_dir_path(self.lab_root, explicit=getattr(self.args, 'shared_dir', None))
            open_folder(path)
            self._append_log(f'Opened LabShare: {path}')
        except Exception as exc:
            self._append_log(f'Failed to open LabShare: {exc}')
            self._toggle_logs(True)

    def _reset_dev(self):
        from tkinter import messagebox
        if self._state in ('booting', 'running', 'stopping'):
            return
        if active_machines():
            messagebox.showwarning(self._t('title'), self._t('reset_busy'))
            return
        if not messagebox.askyesno(self._t('reset_title'), self._t('reset_confirm')):
            return
        dev_dir = self.lab_root / 'work/dev'
        try:
            if dev_dir.exists():
                shutil.rmtree(dev_dir)
            self._append_log('Cleared dev overlay (work/dev).')
            self.headline_lbl.configure(text=self._t('reset_done_head'))
            self.detail_lbl.configure(text=self._t('reset_done_detail'))
        except Exception as exc:
            self._append_log(f'Reset failed: {exc}')
            self._toggle_logs(True)

    def _ask_password_from_worker(self):
        done = threading.Event()
        box = {'pw': None}
        self.events.put(('ask_pw', done, box, None))
        done.wait()
        return box['pw']

    def on_primary(self):
        if self._state in ('idle', 'stopped', 'error'):
            self.start_vm()
        elif self._state in ('booting', 'running'):
            self.request_stop()

    def start_vm(self):
        if self._worker is not None and self._worker.is_alive():
            return
        self.cancel_event.clear()
        self._state = 'booting'
        self._active_step = 0
        self._failed_step = -1
        self._progress = 0.08
        self._indeterminate = True
        self._start_ts = time.monotonic()
        self._minimized_for_desktop = False
        self.args.mode = self.mode

        self._set_badge(self._t('badge_booting'), '#1E3A5F', '#93C5FD')
        self.headline_lbl.configure(text=self._t('boot_headline'))
        self.detail_lbl.configure(text=self._t('boot_detail'))
        self.primary_btn.configure(text=self._t('btn_cancel'), bg='#B45309', hover='#92400E', enabled=True)
        self.reset_btn.configure(enabled=False)
        self._paint_mode_buttons()
        self._paint_steps()
        self._append_log(f'Starting session (mode={self.mode})...')

        self._worker = threading.Thread(target=self._run_worker, daemon=True)
        self._worker.start()

    def request_stop(self):
        if self._state not in ('booting', 'running'):
            return
        self._state = 'stopping'
        self.cancel_event.set()
        self._set_badge(self._t('badge_stopping'), '#78350F', '#FCD34D')
        self.headline_lbl.configure(text=self._t('stop_headline'))
        self.detail_lbl.configure(text=self._t('stop_detail'))
        self.primary_btn.configure(text=self._t('btn_stopping'), enabled=False)
        self._append_log('Stop requested; shutting down viewer and VM...')
        with self._viewer_lock:
            proc = self._viewer_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _on_window_close(self):
        if self._state in ('idle', 'stopped', 'error'):
            self.root.destroy()
            return
        self._close_after_stop = True
        self.request_stop()

    def _run_worker(self):
        def on_progress(stage, title, detail=''):
            self.events.put(('progress', stage, title, detail))

        def on_viewer(proc):
            with self._viewer_lock:
                self._viewer_proc = proc

        try:
            launch_gui_session(
                self.args,
                self.lab_root,
                progress_cb=on_progress,
                cancel_event=self.cancel_event,
                viewer_proc_cb=on_viewer,
                password_cb=self._ask_password_from_worker,
                use_dialogs=False,
            )
            self.events.put(('done', None, None, None))
        except Exception as exc:
            self.events.put(('error', str(exc), None, None))

    def _set_badge(self, text, bg, fg):
        self.badge.configure(text=text, bg=bg, fg=fg)

    def _paint_steps(self):
        for idx, (dot, txt) in enumerate(self.step_rows):
            if idx == self._failed_step:
                dot.configure(text='✕', fg=RED)
                txt.configure(fg='#FCA5A5')
            elif idx < self._active_step:
                dot.configure(text='✓', fg=GREEN)
                txt.configure(fg='#A7F3D0')
            elif idx == self._active_step:
                dot.configure(text='◉', fg=BLUE)
                txt.configure(fg=TEXT)
            else:
                dot.configure(text='○', fg='#64748B')
                txt.configure(fg=MUTED)

    def _draw_progress(self):
        w = max(1, self.pbar.winfo_width())
        h = max(1, self.pbar.winfo_height())
        self.pbar.delete('all')
        if self._state == 'error':
            self.pbar.create_rectangle(0, 0, int(w * max(0.15, self._progress)), h, fill=RED, outline='')
            return
        color = GREEN if self._state in ('running', 'stopped') else (AMBER if self._state == 'stopping' else BLUE)
        if self._indeterminate:
            self._anim_pos = (self._anim_pos + 0.025) % 1.35
            x0 = max(0, int((self._anim_pos - 0.35) * w))
            x1 = min(w, int(self._anim_pos * w))
            self.pbar.create_rectangle(0, 0, int(w * self._progress), h, fill='#1D4ED8', outline='')
            if x1 > x0:
                self.pbar.create_rectangle(x0, 0, x1, h, fill='#60A5FA', outline='')
        else:
            self.pbar.create_rectangle(0, 0, int(w * self._progress), h, fill=color, outline='')

    def _handle_event(self, kind, a, b, c):
        if kind == 'ask_pw':
            from tkinter import simpledialog
            done, box = a, b
            self._restore_window()
            val = simpledialog.askstring(self._t('pw_title'), self._t('pw_prompt'), show='*', parent=self.root)
            box['pw'] = val.strip() if val else None
            done.set()
            return
        if kind == 'progress':
            stage, raw_title, detail = a, b, c
            step_idx, frac = STAGE_TO_STEP.get(stage, (self._active_step, self._progress))
            self._active_step = max(self._active_step, step_idx)
            self._progress = max(self._progress, frac)
            self.headline_lbl.configure(text=localize_stage(stage, raw_title, self.lang))
            if detail:
                self.detail_lbl.configure(text=detail.splitlines()[0][:110])
            self._append_log(f'{raw_title}' + (f' | {detail}' if detail else ''))
            if stage == 'running':
                self._state = 'running'
                self._indeterminate = False
                self._set_badge(self._t('badge_running'), '#064E3B', '#6EE7B7')
                self.headline_lbl.configure(text=self._t('running_headline'))
                self.detail_lbl.configure(text=self._t('running_detail'))
                self.primary_btn.configure(text=self._t('btn_shutdown'), bg='#DC2626', hover='#B91C1C', enabled=True)
                if not self._logs_open and not self._minimized_for_desktop:
                    self._minimized_for_desktop = True
                    self.root.after(2200, self._soft_minimize)
            elif stage == 'shutdown':
                self._state = 'stopping'
                self._indeterminate = True
                self._set_badge(self._t('badge_stopping'), '#78350F', '#FCD34D')
                self.headline_lbl.configure(text=self._t('shutdown_headline'))
                self.primary_btn.configure(text=self._t('btn_stopping'), enabled=False)
                self._restore_window()
            self._paint_steps()
        elif kind == 'done':
            self._state = 'stopped'
            self._active_step = len(self.steps)
            self._progress = 1.0
            self._indeterminate = False
            self._set_badge(self._t('badge_stopped'), '#064E3B', '#6EE7B7')
            self.headline_lbl.configure(text=self._t('done_headline'))
            self.detail_lbl.configure(text=self._t('done_detail'))
            self.primary_btn.configure(text=self._t('btn_restart'), bg=BLUE, hover=BLUE_HOVER, enabled=True)
            self.reset_btn.configure(enabled=True)
            self._paint_mode_buttons()
            self._paint_steps()
            self._restore_window()
            if self._close_after_stop or (self.auto_start and not self._logs_open):
                self.root.after(1400, self.root.destroy)
        elif kind == 'error':
            raw = a or 'Unknown error'
            self._state = 'error'
            self._failed_step = max(0, min(len(self.steps) - 1, self._active_step))
            self._indeterminate = False
            self._set_badge(self._t('badge_error'), '#7F1D1D', '#FCA5A5')
            self.headline_lbl.configure(text=self._t('error_headline'))
            self.detail_lbl.configure(text=friendly_error_hint(raw, self.lang))
            self.primary_btn.configure(text=self._t('btn_restart'), bg=BLUE, hover=BLUE_HOVER, enabled=True)
            self.reset_btn.configure(enabled=True)
            self._paint_mode_buttons()
            self._paint_steps()
            self._append_log(f'ERROR: {raw}')
            self._restore_window()
            self._toggle_logs(True)
            if self._close_after_stop:
                self.root.after(400, self.root.destroy)

    def _soft_minimize(self):
        if self._state == 'running' and not self._logs_open:
            try:
                self.root.iconify()
            except Exception:
                pass

    def _restore_window(self):
        try:
            self.root.deiconify()
            self.root.lift()
        except Exception:
            pass

    def _poll(self):
        while True:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                break
            self._handle_event(*ev)
        if self._start_ts is not None and self._state in ('booting', 'running', 'stopping'):
            sec = int(time.monotonic() - self._start_ts)
            self.timer_lbl.configure(text=f'{sec // 60:02d}:{sec % 60:02d}')
        self._draw_progress()
        self.root.after(60, self._poll)

    def run(self):
        self.root.mainloop()
        return 0 if self._state != 'error' else 1


def launch_ui_shell(args, lab_root):
    if host_os() == 'linux' and not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'):
        return launch_gui_session(args, lab_root)
    try:
        import tkinter  # noqa: F401
    except Exception:
        return launch_gui_session(args, lab_root)
    app = WinLabLauncherUI(args, lab_root)
    return app.run()
