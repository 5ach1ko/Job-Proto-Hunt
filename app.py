import gmail_sync
import webbrowser
from library import BRANDS
import logging, os, queue, threading, tkinter as tk
from tkinter import ttk, messagebox
from core import check, review, locate, ApiError
from library_ui import LibraryPage, button as library_button
from pdf_ui import PdfConvertPage
import preferences
import search_receiver
try:
    import search_import
except ImportError:
    search_import = None


API_KEY_FILENAME = preferences.API_KEY_FILENAME
SOURCE_LOG_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), 'logs', 'search')
SOURCE_REFRESH_DELAY_SECONDS = 3.0
SOURCE_REFRESH_DELAY_MS = int(SOURCE_REFRESH_DELAY_SECONDS * 1000)
SOURCE_PUMP_INTERVAL_MS = 40
SOURCE_PUMP_BACKOFF_BASE_MS = 250
SOURCE_PUMP_BACKOFF_MAX_MS = 5000
SOURCE_PUMP_ERROR_FOOTER = "Browser import · Background error. Retrying shortly."
SOURCE_PUMP_RECOVERED_FOOTER = "Browser import · Background processing resumed."
SOURCE_PUMP_FAILURE_LOG = "source import pump failed; retrying with backoff"
SOURCE_PUMP_SCHEDULE_LOG = "source import pump reschedule failed"
SOURCE_PUMP_CANCEL_LOG = "source import pump cancel failed"
SOURCE_PUMP_FOOTER_LOG = "source import pump footer update failed"
SOURCE_REFRESH_CANCEL_LOG = "source import refresh cancel failed"
SOURCE_REFRESH_FLUSH_LOG = "source import refresh flush failed"
SOURCE_STOP_LOG = "source import receiver stop failed"
SOURCE_FOOTER_LOG = "source import footer update failed"
SOURCE_DIALOG_CLOSE_LOG = "source import dialog close failed"
SOURCE_DIALOG_REFRESH_LOG = "source import dialog refresh schedule failed"


class SourceRefreshScheduler:
    """Coalesce library reloads after source-import item writes.

    Successful writes only mark the library dirty.  An explicit end flushes
    once; if the extension disappears without sending end, the fallback timer
    flushes three seconds after the last write.  Every write resets that timer
    so no refresh is dropped.  Reload failures keep the dirty flag and retry,
    and are reported through ``last_error`` instead of breaking an import.
    """

    def __init__(self, reload, schedule_ms, cancel, *,
                 delay_ms=SOURCE_REFRESH_DELAY_MS):
        self._reload = reload
        self._schedule_ms = schedule_ms
        self._cancel = cancel
        self._delay_ms = int(delay_ms)
        self._dirty = False
        self._timer = None
        self._last_error = None

    @property
    def dirty(self):
        return self._dirty

    @property
    def last_error(self):
        return self._last_error

    def _cancel_timer(self):
        handle = self._timer
        self._timer = None
        if handle is not None:
            try:
                self._cancel(handle)
            except Exception:
                logging.warning(SOURCE_REFRESH_CANCEL_LOG)

    def _arm_timer(self):
        self._cancel_timer()
        if not self._dirty:
            return
        try:
            self._timer = self._schedule_ms(self._delay_ms, self._on_timer)
        except Exception as exc:
            self._timer = None
            self._last_error = exc

    def mark_dirty(self):
        """Record a write without reloading; restart the 3s fallback timer."""
        self._dirty = True
        self._arm_timer()

    def _on_timer(self):
        self._timer = None
        if self._dirty:
            self.flush()

    def flush(self):
        """Reload once if dirty; never raise into the import path."""
        self._cancel_timer()
        if not self._dirty:
            return True
        try:
            self._reload()
        except Exception as exc:
            self._last_error = exc
            if self._dirty:
                self._arm_timer()
            return False
        self._dirty = False
        self._last_error = None
        return True


class SourcePumpRunner:
    """Run receiver.pump() on the Tk thread with safe error reporting.

    A pump failure is surfaced through a fixed footer message and a fixed
    diagnostic log entry without the raw exception text.  Retries use
    exponential backoff and only one timer is ever pending.
    """

    def __init__(self, get_receiver, schedule_ms, cancel, *, set_footer=None,
                 interval_ms=SOURCE_PUMP_INTERVAL_MS,
                 backoff_base_ms=SOURCE_PUMP_BACKOFF_BASE_MS,
                 backoff_max_ms=SOURCE_PUMP_BACKOFF_MAX_MS):
        self._get_receiver = get_receiver
        self._schedule_ms = schedule_ms
        self._cancel = cancel
        self._set_footer_callback = set_footer
        self._interval_ms = int(interval_ms)
        self._backoff_base_ms = int(backoff_base_ms)
        self._backoff_max_ms = int(backoff_max_ms)
        self._timer = None
        self._stopped = False
        self._failures = 0
        self._reported_failure = False

    def _cancel_timer(self):
        handle = self._timer
        self._timer = None
        if handle is not None:
            try:
                self._cancel(handle)
            except Exception:
                logging.warning(SOURCE_PUMP_CANCEL_LOG)

    def _set_footer(self, text):
        if self._set_footer_callback is None:
            return
        try:
            self._set_footer_callback(text)
        except Exception:
            logging.warning(SOURCE_PUMP_FOOTER_LOG)

    def _arm(self, delay_ms):
        self._cancel_timer()
        if self._stopped:
            return
        try:
            self._timer = self._schedule_ms(int(delay_ms), self._on_timer)
        except Exception:
            self._timer = None
            logging.warning(SOURCE_PUMP_SCHEDULE_LOG)

    def start(self):
        if self._timer is not None:
            return
        self._stopped = False
        self._failures = 0
        self._reported_failure = False
        self._arm(self._interval_ms)

    def stop(self):
        self._stopped = True
        self._cancel_timer()

    def _on_timer(self):
        self._timer = None
        if self._stopped:
            return
        try:
            receiver = self._get_receiver()
        except Exception:
            receiver = None
            logging.warning(SOURCE_PUMP_FAILURE_LOG)
            self._retry_after_failure()
            return
        if receiver is None or getattr(receiver, "closed", False):
            return
        try:
            receiver.pump()
        except Exception:
            logging.warning(SOURCE_PUMP_FAILURE_LOG)
            self._retry_after_failure()
            return
        self._failures = 0
        if self._reported_failure:
            self._reported_failure = False
            self._set_footer(SOURCE_PUMP_RECOVERED_FOOTER)
        self._arm(self._interval_ms)

    def _retry_after_failure(self):
        self._failures += 1
        self._reported_failure = True
        self._set_footer(SOURCE_PUMP_ERROR_FOOTER)
        delay = self._backoff_base_ms * (2 ** min(self._failures - 1, 10))
        self._arm(min(self._backoff_max_ms, delay))


def api_key_path():
    return preferences.api_key_path()


def load_api_key():
    return preferences.load_api_key()


def save_api_key(value):
    return preferences.save_api_key(value)


def clear_api_key():
    return preferences.clear_api_key()

def main():
    root=tk.Tk()
    root.title('Job Proto Hunt  ·  Melbourne job library')
    root.minsize(940,620)
    root.geometry(f'{min(1280,root.winfo_screenwidth()-60)}x{min(810,root.winfo_screenheight()-100)}')
    root.configure(bg='#132d39')
    tk.Label(root,text='JOB PROTO HUNT     /     Melbourne',bg='#132d39',fg='white',
             font=('Segoe UI',17,'bold'),pady=16).pack(anchor='w',padx=25)
    tabs=ttk.Notebook(root)
    tabs.pack(fill='both',expand=True)
    library=LibraryPage(tabs)
    tabs.add(library,text='   Job library   ')
    panel=tk.Frame(tabs,bg='#f5f7fa',padx=25,pady=12)
    tabs.add(panel,text='   Models & location   ')
    pdf_page=PdfConvertPage(tabs)
    tabs.add(pdf_page,text='   Word to PDF   ')
    source_refresh=SourceRefreshScheduler(
        reload=library.reload,
        schedule_ms=lambda ms,callback: root.after(ms,callback),
        cancel=lambda handle: root.after_cancel(handle),
        delay_ms=SOURCE_REFRESH_DELAY_MS)
    source_state={'receiver':None,'error':'','dialog':None}
    source_pump=SourcePumpRunner(
        get_receiver=lambda: source_state.get('receiver'),
        schedule_ms=lambda ms,callback: root.after(ms,callback),
        cancel=lambda handle: root.after_cancel(handle),
        set_footer=lambda text: library.footer.config(text=text))
    def stop_source_import():
        source_pump.stop()
        receiver=source_state['receiver']
        if receiver is not None:
            try:
                receiver.stop()
            except Exception:
                logging.warning(SOURCE_STOP_LOG)
        try:
            source_refresh.flush()
        except Exception:
            logging.warning(SOURCE_REFRESH_FLUSH_LOG)
    def close_all():
        reason=library.shutdown_block_reason(pdf_page)
        if reason:
            title="Importing" if getattr(library,"busy",False) else "Cannot exit yet"
            messagebox.showinfo(title,reason,parent=root)
            return
        stop_source_import()
        pdf_page.shutdown()
        library.close(preflight=False)
    root.protocol('WM_DELETE_WINDOW',close_all)
    def on_root_destroy(event):
        if event.widget is root:
            stop_source_import()
    root.bind('<Destroy>',on_root_destroy,add='+')
    def label(s,bold=False):
        w=tk.Label(panel,text=s,bg='#f5f7fa',fg='#143247',anchor='w',justify='left',
            font=('Segoe UI',11,'bold' if bold else 'normal'),wraplength=840)
        w.pack(fill='x',pady=4)
        return w
    def entry(v='',secret=False):
        e=ttk.Entry(panel,font=('Segoe UI',12),show='*' if secret else '')
        e.insert(0,v)
        e.pack(fill='x',ipady=4)
        return e
    label('01    DeepSeek API  ·  Preflight check',True)
    label('The encrypted Windows cache takes priority over JPH_USERNAME_DEEPSEEK_API_KEY. The environment key is not saved automatically. Technical review sends REVIEW.md and incurs API charges. Clear key removes only this app’s cache. It leaves environment variables, DSH and Gmail credentials unchanged.')
    cached_key=load_api_key().strip()
    if cached_key:
        initial_key=cached_key
        key_source='cache'
    else:
        env_key=(os.getenv('JPH_USERNAME_DEEPSEEK_API_KEY','') or '').strip()
        if env_key:
            initial_key=env_key
            key_source='env'
        else:
            initial_key=''
            key_source='none'
    key_state={'manual':False,'loading':False}
    key_var=tk.StringVar(value=initial_key)
    key=ttk.Entry(panel,textvariable=key_var,font=('Segoe UI',12),show='*')
    key.pack(fill='x',ipady=4)
    if key_source=='cache':
        key_status=label('Key loaded from the encrypted cache. It takes priority over the environment variable.')
        key_status.configure(fg='#006957')
    elif key_source=='env':
        key_status=label('Using JPH_USERNAME_DEEPSEEK_API_KEY. Key masked and not cached.')
        key_status.configure(fg='#8a3b12')
    else:
        key_status=label('No key configured. Enter a key to check or save it.')
        key_status.configure(fg='#8a3b12')
    library.model_key=key.get
    def on_key_change(*args):
        if not key_state['loading']:
            key_state['manual']=True
    key_var.trace_add('write',on_key_change)
    def save_key():
        token=key.get().strip()
        if not token:
            key_status.configure(text='Enter a key before saving.',fg='#a63c25')
            return
        if save_api_key(token) is not False:
            key_state['manual']=False
            key_status.configure(
                text='Key saved with Windows DPAPI for the current account only.',
                fg='#006957')
        else:
            key_status.configure(
                text='Could not encrypt or cache the key. No plaintext was saved.',
                fg='#a63c25')
    def clear_key():
        if clear_api_key() is not False:
            key_state['loading']=True
            try:
                key_var.set('')
            finally:
                key_state['loading']=False
            key_state['manual']=False
            key_status.configure(
                text='Local key cleared. Environment variables, DSH and Gmail credentials were not changed.',
                fg='#006957')
            status.configure(text='Cleared the cached key for this app.',fg='#006957')
        else:
            key_status.configure(
                text='Could not remove the encrypted cache file.',
                fg='#a63c25')
    key_line=tk.Frame(panel,bg='#f5f7fa')
    key_line.pack(fill='x',pady=(4,0))
    save_btn=ttk.Button(key_line,text='Save key',command=save_key)
    save_btn.pack(side='left',ipady=2)
    clear_btn=ttk.Button(key_line,text='Clear key',command=clear_key)
    clear_btn.pack(side='left',padx=8,ipady=2)
    line=tk.Frame(panel,bg='#f5f7fa')
    line.pack(fill='x',pady=8)
    status=label('')
    results=queue.Queue()
    def poll():
        if results.empty():
            root.after(100,poll)
            return
        ok,msg,cached,cache_failed=results.get()
        status.configure(text=msg,fg='#006957' if ok else '#a63c25')
        if ok and cached:
            key_state['manual']=False
            key_status.configure(
                text='Key saved with Windows DPAPI for the current account only.',
                fg='#006957')
        elif ok and cache_failed:
            key_status.configure(
                text='Key verified but caching failed. No plaintext was saved.',
                fg='#a63c25')
        for w in [a,b,save_btn,clear_btn,key]: w.configure(state='normal')
    def run(fn):
        token=key.get().strip()
        manual=bool(key_state['manual'])
        for w in [a,b,save_btn,clear_btn,key]: w.configure(state='disabled')
        status.configure(
            text='Checking balance…' if fn==check else 'Checking balance and requesting a technical review…',
            fg='#143247')
        def worker():
            try:
                msg=fn(token)
            except ApiError as e:
                results.put((False,str(e),False,False))
                return
            except Exception:
                results.put((False,'Check the response format or file permissions.',False,False))
                return
            cached=False
            cache_failed=False
            if manual and token:
                cached=save_api_key(token) is not False
                cache_failed=not cached
            results.put((True,msg,cached,cache_failed))
        threading.Thread(target=worker,daemon=True).start()
        root.after(100,poll)
    a=ttk.Button(line,text='Check API & balance',command=lambda:run(check))
    b=ttk.Button(line,text='Request technical review',command=lambda:run(review))
    a.pack(side='left',ipady=4)
    b.pack(side='left',padx=8,ipady=4)
    ttk.Separator(panel).pack(fill='x',pady=10)
    label('02    Melbourne location  ·  Offline check',True)
    label('Job location (suburb, city or postcode)')
    job=entry('Glen Waverley VIC 3150')
    label('Company address (if location is unclear)')
    company=entry()
    result=label('',True)
    def update(*args):
        state,reason=locate(job.get(),company.get())
        result.configure(text=state+'    /    '+reason,fg='#006957' if state=='Keep' else '#a63c25')
    for e in [job,company]: e.bind('<KeyRelease>',update)
    ttk.Button(panel,text='Check again',command=update).pack(anchor='w')
    update()

    source_status_labels={"added":"Added","updated":"Updated","existing":"Existing",
                          "archived":"Archived","deleted":"Marked deleted","partial":"Partially updated"}
    def source_import_item(item):
        try:
            module=search_import
            if module is None:
                import search_import as module
            status=module.import_item(library.db,item)
        except Exception:
            source_refresh.mark_dirty()
            try:
                library.footer.config(text="Browser import failed. Some or all records were not saved.")
            except Exception:
                logging.warning(SOURCE_FOOTER_LOG)
            raise
        source_refresh.mark_dirty()
        try:
            if isinstance(status,str) and status in source_status_labels:
                title=str(item.get("title") or item.get("id") or "Untitled job").strip()
                if len(title)>36:
                    title=title[:35]+"…"
                library.footer.config(
                    text=f"Browser import · {BRANDS.get(item.get('source','linkedin'),'Other')} · {source_status_labels[status]}: {title}")
            else:
                library.footer.config(text="Browser import · Unexpected status. Check the library.")
        except Exception:
            logging.warning(SOURCE_FOOTER_LOG)
        return status
    def source_authorize(origin):
        return search_receiver.ask_permission_dialog(
            root,origin,timeout_seconds=search_receiver.START_CONFIRM_TIMEOUT)
    def source_end(origin):
        refreshed=source_refresh.flush()
        try:
            if refreshed:
                library.footer.config(text="Browser import · Extension ended the session.")
            else:
                library.footer.config(
                    text="Browser import · Session ended. Retrying library refresh.")
        except Exception:
            logging.warning(SOURCE_FOOTER_LOG)
    try:
        receiver=search_receiver.SearchReceiver(
            port=search_receiver.DEFAULT_PORT,
            authorize=source_authorize,
            import_job=source_import_item,
            on_end=source_end,
            log_dir=SOURCE_LOG_DIR)
        receiver.start()
        source_state['receiver']=receiver
    except OSError:
        source_state['error']="Port 47631 unavailable. It may be in use."
    except Exception:
        source_state['error']="Cannot start the import service"

    def source_wake_status():
        try:
            return search_receiver.wake_protocol_status(
                app_path=os.path.abspath(__file__))
        except Exception:
            return 'error'

    def open_source_dialog():
        existing=source_state.get('dialog')
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    return
            except tk.TclError:
                logging.warning(SOURCE_DIALOG_CLOSE_LOG)
            source_state['dialog']=None
        win=tk.Toplevel(root)
        win.title('Browser import')
        win.transient(root)
        win.geometry('760x680')
        win.minsize(700,600)
        source_state['dialog']=win
        body=tk.Frame(win,bg='#f5f7fa',padx=22,pady=18)
        body.pack(fill='both',expand=True)
        tk.Label(body,text='Browser import',bg='#f5f7fa',fg='#143247',
                 font=('Segoe UI',14,'bold'),anchor='w').pack(fill='x')
        sites=tk.Frame(body,bg='#f5f7fa')
        sites.pack(fill='x',pady=(8,0))
        for brand,url in (("LinkedIn","https://www.linkedin.com/jobs/search/"),
                          ("SEEK","https://au.seek.com/"),
                          ("Indeed","https://au.indeed.com/")):
            ttk.Button(sites,text="Open "+brand,
                       command=lambda u=url:webbrowser.open_new_tab(u)).pack(side='left',padx=(0,8))
        usage=("Search with the extension installed. Select a job and check the right pane. Click Import all jobs on this page once per page.\n"
               "Use Open link to switch between posts and Link post to connect the same job across sites.\n"
               "logs/search records time, source, page, job ID, status and reason only. No body text, tokens or links.\n"
               "Approve the extension here on first connection. Approval lasts until you exit.\n"
               "The receiver listens on 127.0.0.1 only. It checks Host, Origin, headers and JSON, limits requests to 1 MB and "
               "blocks cross-origin web requests. Sessions expire on completion, timeout or exit.")
        tk.Label(body,text=usage,bg='#f5f7fa',fg='#143247',
                 font=('Segoe UI',10),justify='left',anchor='w',
                 wraplength=600).pack(fill='x',pady=(8,12))
        status_box=tk.Frame(body,bg='white',highlightthickness=1,
                            highlightbackground='#c8d6dc',padx=14,pady=12)
        status_box.pack(fill='x')
        service_label=tk.Label(status_box,text='',bg='white',fg='#143247',
                               font=('Segoe UI',10,'bold'),anchor='w',
                               justify='left',wraplength=570)
        ext_label=tk.Label(status_box,text='',bg='white',fg='#143247',
                           font=('Segoe UI',10),anchor='w',
                           justify='left',wraplength=570)
        session_label=tk.Label(status_box,text='',bg='white',fg='#143247',
                               font=('Segoe UI',10),anchor='w',
                               justify='left',wraplength=570)
        wake_label=tk.Label(status_box,text='',bg='white',fg='#143247',
                            font=('Segoe UI',10),anchor='w',
                            justify='left',wraplength=570)
        focus_label=tk.Label(status_box,text='',bg='white',fg='#8a3b12',
                             font=('Segoe UI',10),anchor='w',
                             justify='left',wraplength=570)
        for w in (service_label,ext_label,session_label,wake_label,focus_label):
            w.pack(fill='x',pady=3)
        tk.Label(body,text=("Windows launch protocol for this user jph-import://open (optional, off by default):\n"
                            "Enable manually to write to HKCU\\Software\\Classes\\jph-import, "
                            "It starts this copy of app.py with pythonw and passes no URL or arguments. "
                            "Other handlers will not be overwritten."),
                 bg='#f5f7fa',fg='#476573',font=('Segoe UI',9),
                 justify='left',anchor='w',wraplength=600).pack(fill='x',pady=(12,0))

        def set_footer(text):
            try:
                library.footer.config(text=text)
            except Exception:
                logging.warning(SOURCE_FOOTER_LOG)
        def refresh_status(schedule=True):
            try:
                if not win.winfo_exists():
                    return
            except tk.TclError:
                return
            current=source_state.get('receiver')
            if current is not None and not current.closed:
                service_text=(f"Running · Listening only on 127.0.0.1:{current.port} · "
                              "Waiting for extension")
                try:
                    approved=current.approved_origins()
                    sessions=current.active_sessions()
                except Exception:
                    approved=[]
                    sessions=0
                ext_text=("Approved for this run: "+(", ".join(approved) if approved
                                             else "None yet (approve here on first connection)"))
                session_text=f"Active sessions: {sessions} (expire on completion or timeout)"
            else:
                if current is not None:
                    reason="Service stopped"
                else:
                    reason=source_state.get('error') or "Not started"
                service_text=(f"Not running · {reason} · Other features are available")
                ext_text="Approved for this run: —"
                session_text="Active sessions: 0"
            wake=source_wake_status()
            if wake=='enabled':
                wake_text="Launch protocol jph-import://open: Enabled for this Windows user"
            elif wake=='other':
                wake_text="Launch protocol jph-import://open: Another handler exists. No changes made"
            elif wake=='unsupported':
                wake_text="Launch protocol jph-import://open: Registry unavailable on this system"
            elif wake=='error':
                wake_text="Launch protocol jph-import://open: Cannot read settings. No changes made"
            else:
                wake_text="Launch protocol jph-import://open: Disabled (optional)"
            service_label.config(text=service_text)
            ext_label.config(text=ext_text)
            session_label.config(text=session_text)
            wake_label.config(text=wake_text)
            focus_label.config(
                text="Keep this window open while connecting. Start the app manually if the window or service is unavailable.")
            if schedule:
                try:
                    win.after(1000,refresh_status)
                except tk.TclError:
                    logging.warning(SOURCE_DIALOG_REFRESH_LOG)
        def enable_wake():
            try:
                search_receiver.enable_wake_protocol(
                    app_path=os.path.abspath(__file__))
            except search_receiver.WakeProtocolError as exc:
                messagebox.showerror("Cannot enable launch protocol",str(exc),parent=win)
            except Exception:
                messagebox.showerror(
                    "Cannot enable launch protocol",
                    "Cannot register the protocol. Other handlers were not modified.",parent=win)
            else:
                set_footer("Browser import · Enabled jph-import://open launch protocol for this user without URL or arguments.")
            refresh_status(schedule=False)
        def disable_wake():
            try:
                search_receiver.disable_wake_protocol(
                    app_path=os.path.abspath(__file__))
            except search_receiver.WakeProtocolError as exc:
                messagebox.showerror("Cannot disable launch protocol",str(exc),parent=win)
            except Exception:
                messagebox.showerror(
                    "Cannot disable launch protocol",
                    "Could not remove the protocol. Other handlers were not modified.",parent=win)
            else:
                set_footer("Browser import · Disabled jph-import://open launch protocol.")
            refresh_status(schedule=False)
        def open_log_dir():
            try:
                os.makedirs(SOURCE_LOG_DIR,exist_ok=True)
                if hasattr(os,'startfile'):
                    os.startfile(SOURCE_LOG_DIR)
                else:
                    messagebox.showinfo("Browser import logs",SOURCE_LOG_DIR,parent=win)
            except Exception:
                messagebox.showerror(
                    "Cannot open log folder",
                    "Cannot create or open the import log folder.",parent=win)
        def close_dialog():
            if source_state.get('dialog') is win:
                source_state['dialog']=None
            try:
                win.destroy()
            except Exception:
                logging.warning(SOURCE_DIALOG_CLOSE_LOG)
        actions=tk.Frame(body,bg='#f5f7fa')
        actions.pack(fill='x',pady=(14,0))
        ttk.Button(actions,text='Enable launch protocol',command=enable_wake).pack(side='left')
        ttk.Button(actions,text='Disable launch protocol',command=disable_wake).pack(side='left',padx=(8,0))
        ttk.Button(actions,text='Open logs',command=open_log_dir).pack(side='left',padx=(8,0))
        ttk.Button(actions,text='Refresh status',
                   command=lambda:refresh_status(schedule=False)).pack(side='left',padx=(8,0))
        ttk.Button(actions,text='Close',command=close_dialog).pack(side='right')
        win.protocol('WM_DELETE_WINDOW',close_dialog)
        def on_dialog_destroy(event):
            if event.widget is win and source_state.get('dialog') is win:
                source_state['dialog']=None
        win.bind('<Destroy>',on_dialog_destroy,add='+')
        refresh_status()

    if getattr(library,'actions',None):
        library.source_import_button=library_button(
            library.actions[0].master,'Browser import',open_source_dialog)

    if source_state['receiver'] is not None:
        source_pump.start()

    import window_health
    ui_health=window_health.install(root)
    try:
        root.mainloop()
    finally:
        ui_health.shutdown()

if __name__=='__main__': main()
