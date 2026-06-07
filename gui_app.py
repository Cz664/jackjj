#!/usr/bin/env python3
"""Hurricane Eye v2 - Native Desktop GUI"""
import os, sys, time, threading, queue, subprocess, json, webbrowser
import tkinter as tk
from tkinter import font, ttk, messagebox, filedialog

PROJ_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(PROJ_DIR)
sys.path.insert(0, PROJ_DIR)

class FlatButton(tk.Frame):
    """自定义扁平化美观按钮，解决 macOS 下 Tkinter 按钮背景色不生效的问题，并加入悬停动态效果。"""
    def __init__(self, parent, text, command=None, bg="#ff3d5a", fg="white", 
                 hover_bg="#ff5c77", active_bg="#e0354e", font=("Helvetica", 14, "bold"), **kwargs):
        super().__init__(parent, bg=bg, cursor="hand2", **kwargs)
        self.command = command
        self.bg_color = bg
        self.fg_color = fg
        self.hover_bg = hover_bg
        self.active_bg = active_bg
        
        self.lbl = tk.Label(self, text=text, bg=self.bg_color, fg=self.fg_color, font=font, cursor="hand2")
        self.lbl.pack(expand=True, fill=tk.BOTH, padx=20, pady=8)
        
        # 绑定事件处理悬停与点击
        self.lbl.bind("<Enter>", self.on_enter)
        self.lbl.bind("<Leave>", self.on_leave)
        self.lbl.bind("<Button-1>", self.on_press)
        self.lbl.bind("<ButtonRelease-1>", self.on_release)
        self.bind("<Enter>", self.on_enter)
        self.bind("<Leave>", self.on_leave)
        self.bind("<Button-1>", self.on_press)
        self.bind("<ButtonRelease-1>", self.on_release)

    def on_enter(self, event):
        self.config(bg=self.hover_bg)
        self.lbl.config(bg=self.hover_bg)

    def on_leave(self, event):
        self.config(bg=self.bg_color)
        self.lbl.config(bg=self.bg_color)

    def on_press(self, event):
        self.config(bg=self.active_bg)
        self.lbl.config(bg=self.active_bg)

    def on_release(self, event):
        self.config(bg=self.hover_bg)
        self.lbl.config(bg=self.hover_bg)
        if self.command:
            self.command()
            
    def set_state(self, text=None, bg=None, fg=None, hover_bg=None, active_bg=None):
        if text: self.lbl.config(text=text)
        if fg: self.lbl.config(fg=fg)
        if bg: 
            self.bg_color = bg
            self.config(bg=bg)
            self.lbl.config(bg=bg)
        if hover_bg: self.hover_bg = hover_bg
        if active_bg: self.active_bg = active_bg

class GUIApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Hurricane Eye v2 - Desktop")
        self.root.geometry("900x600")
        self.root.configure(bg="#0a0a0f")
        
        self.log_queue = queue.Queue()
        self.harvest_proc = None
        self.harvest_stop = False
        self.key_count = 0
        
        self._setup_ui()
        self.root.after(100, self._process_logs)
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def _setup_ui(self):
        # Top Frame (Header)
        top_frame = tk.Frame(self.root, bg="#111118", height=50)
        top_frame.pack(fill=tk.X, side=tk.TOP)
        
        title = tk.Label(top_frame, text="🌀 Hurricane Eye v2", bg="#111118", fg="#00e5ff", 
                         font=("Helvetica", 16, "bold"))
        title.pack(side=tk.LEFT, padx=20, pady=10)
        
        self.lbl_stats = tk.Label(top_frame, text="目标: - | 存活: 0 | Key: 0 | 代理失败: 0", 
                                  bg="#111118", fg="#c8c8d4", font=("Helvetica", 12))
        self.lbl_stats.pack(side=tk.RIGHT, padx=20, pady=10)

        # Bottom Frame (Footer)
        btm_frame = tk.Frame(self.root, bg="#111118", height=60)
        btm_frame.pack(fill=tk.X, side=tk.BOTTOM)
        
        # 使用自定义的 FlatButton
        self.btn_toggle = FlatButton(btm_frame, text="⚡ 开始收割", bg="#ff3d5a", fg="white",
                                     hover_bg="#ff5c77", active_bg="#e0354e",
                                     font=("Helvetica", 14, "bold"), command=self.toggle_harvest)
        self.btn_toggle.pack(side=tk.LEFT, padx=20, pady=10)
        
        # 优化状态指示器 (带圆点)
        self.status_circle = tk.Label(btm_frame, text="●", fg="#5c5c7a", bg="#111118", font=("Helvetica", 16))
        self.status_circle.pack(side=tk.LEFT, padx=(10, 0), pady=10)
        
        self.lbl_status = tk.Label(btm_frame, text="待命", bg="#111118", fg="#5c5c7a", font=("Helvetica", 12))
        self.lbl_status.pack(side=tk.LEFT, padx=(4, 10), pady=10)
        
        # 添加功能按钮
        btn_report = FlatButton(btm_frame, text="📊 报告", bg="#1e1e2e", fg="#c8c8d4",
                               hover_bg="#2a2a3c", active_bg="#0a0a0f",
                               font=("Helvetica", 12), command=self.view_report)
        btn_report.pack(side=tk.RIGHT, padx=5, pady=10)
        
        btn_config = FlatButton(btm_frame, text="⚙️ 配置", bg="#1e1e2e", fg="#c8c8d4",
                               hover_bg="#2a2a3c", active_bg="#0a0a0f",
                               font=("Helvetica", 12), command=self.edit_config)
        btn_config.pack(side=tk.RIGHT, padx=5, pady=10)
        
        btn_keys = FlatButton(btm_frame, text="🔑 密钥", bg="#1e1e2e", fg="#c8c8d4",
                             hover_bg="#2a2a3c", active_bg="#0a0a0f",
                             font=("Helvetica", 12), command=self.view_keys)
        btn_keys.pack(side=tk.RIGHT, padx=5, pady=10)
        
        btn_cleanup = FlatButton(btm_frame, text="🧹 清理", bg="#1e1e2e", fg="#c8c8d4",
                                hover_bg="#2a2a3c", active_bg="#0a0a0f",
                                font=("Helvetica", 12), command=self.cleanup_data)
        btn_cleanup.pack(side=tk.RIGHT, padx=5, pady=10)
        
        btn_clear = FlatButton(btm_frame, text="清屏", bg="#1e1e2e", fg="#c8c8d4", 
                               hover_bg="#2a2a3c", active_bg="#0a0a0f",
                               font=("Helvetica", 12), command=self.clear_console)
        btn_clear.pack(side=tk.RIGHT, padx=(5, 20), pady=10)

        # Console Text
        self.console = tk.Text(self.root, bg="#0a0a0f", fg="#c8c8d4", font=("Menlo", 12),
                               wrap=tk.WORD, borderwidth=0, highlightthickness=0)
        self.console.pack(fill=tk.BOTH, expand=True, padx=20, pady=15)
        
        # Tags for colored output
        self.console.tag_config("INFO", foreground="#c8c8d4")
        self.console.tag_config("WARNING", foreground="#ffc107")
        self.console.tag_config("ERROR", foreground="#ff3d5a")
        self.console.tag_config("OUT", foreground="#00e5ff")
        self.console.tag_config("KEY", foreground="#00e676", font=("Menlo", 12, "bold"))
        
    def _read_stream(self, stream):
        while True:
            ln = stream.readline()
            if not ln: break
            s = ln.strip()
            if s:
                self.log_queue.put({"l": "OUT", "m": s})

    def _worker(self):
        self.harvest_stop = False
        try:
            # Check if virtual environment exists and use its python executable
            venv_python = os.path.join(PROJ_DIR, "venv", "bin", "python")
            python_cmd = venv_python if os.path.exists(venv_python) else sys.executable

            self.harvest_proc = subprocess.Popen(
                [python_cmd, "gateway_hunter.py"],
                cwd=PROJ_DIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True, bufsize=1,
                env=os.environ.copy()
            )
            self.log_queue.put({"l": "INFO", "m": "🌀 Hurricane Eye v2 收割引擎已就绪"})
            
            t1 = threading.Thread(target=self._read_stream, args=(self.harvest_proc.stdout,), daemon=True)
            t2 = threading.Thread(target=self._read_stream, args=(self.harvest_proc.stderr,), daemon=True)
            t1.start(); t2.start()
            
            while self.harvest_proc.poll() is None and not self.harvest_stop:
                time.sleep(0.5)
                
            if self.harvest_stop and self.harvest_proc.poll() is None:
                self.log_queue.put({"l": "INFO", "m": "发送停止信号..."})
                try:
                    self.harvest_proc.terminate()
                    self.harvest_proc.wait(timeout=3)
                except:
                    self.harvest_proc.kill()
                    
            rc = self.harvest_proc.poll()
            msg = "已停止" if self.harvest_stop else f"已完成 (exit={rc})"
            self.log_queue.put({"event": "done", "msg": msg})
        except Exception as e:
            self.log_queue.put({"event": "error", "msg": f"{type(e).__name__}: {str(e)}"})
            self.log_queue.put({"event": "done", "msg": "抛出异常，已终止"})
        finally:
            self.harvest_stop = True
            self.harvest_proc = None

    def toggle_harvest(self):
        if self.harvest_proc and self.harvest_proc.poll() is None:
            # 正在运行 -> 停止
            self.harvest_stop = True
            self.btn_toggle.set_state(text="⏹ 停止中...", bg="#5c5c7a", hover_bg="#6c6c8a")
            self.status_circle.config(fg="#ffc107") # 黄色警示状态
            self.lbl_status.config(text="正在停止...")
        else:
            # 启动
            self.btn_toggle.set_state(text="⏹ 停止", bg="#00e5ff", fg="#0a0a0f", hover_bg="#33eeff", active_bg="#00b3cc")
            self.status_circle.config(fg="#00e676") # 绿色闪烁状态 (使用亮绿代表进行中)
            self.lbl_status.config(text="收割中...", fg="#c8c8d4")
            threading.Thread(target=self._worker, daemon=True).start()
            
    def _process_logs(self):
        while not self.log_queue.empty():
            try:
                item = self.log_queue.get_nowait()
            except queue.Empty:
                break
                
            if item.get("event") == "done":
                self.btn_toggle.set_state(text="⚡ 开始收割", bg="#ff3d5a", fg="white", hover_bg="#ff5c77", active_bg="#e0354e")
                self.status_circle.config(fg="#5c5c7a")
                self.lbl_status.config(text=item.get("msg", "待命"), fg="#5c5c7a")
            elif item.get("event") == "error":
                self.append_log("ERROR", item["msg"])
            else:
                msg = item.get("m", "")
                lvl = item.get("l", "INFO")
                # 简单解析网关引擎的输出内容识别 Key 和 状态
                if "★ hit" in msg.lower() or "sk-" in msg or "AIza" in msg:
                    lvl = "KEY"
                    self.key_count += 1
                    self.update_stats(kc=self.key_count)
                
                self.append_log(lvl, msg)
                
        self.root.after(100, self._process_logs)
        
    def update_stats(self, tg="-", al="0", kc=None, pf="0"):
        if kc is None: kc = self.key_count
        self.lbl_stats.config(text=f"目标: {tg} | 存活: {al} | Key: {kc} | 代理失败: {pf}")

    def append_log(self, level, msg):
        self.console.insert(tk.END, f"{msg}\n", level)
        # 保持滚动条在最底部
        self.console.see(tk.END)
        # 限制日志行数避免内存溢出 (保留最后2000行)
        lines = int(self.console.index('end-1c').split('.')[0])
        if lines > 2000:
            self.console.delete("1.0", f"{lines-2000}.0")

    def clear_console(self):
        self.console.delete("1.0", tk.END)

    def view_report(self):
        """查看生成的报告"""
        report_dir = os.path.join(PROJ_DIR, "reports")
        if not os.path.exists(report_dir):
            messagebox.showinfo("提示", "报告目录不存在")
            return
        
        # 查找最新的HTML报告
        html_files = [f for f in os.listdir(report_dir) if f.endswith('.html')]
        if not html_files:
            messagebox.showinfo("提示", "暂无报告")
            return
        
        latest_report = sorted(html_files)[-1]
        report_path = os.path.join(report_dir, latest_report)
        webbrowser.open(f"file://{report_path}")
        self.log_queue.put({"l": "INFO", "m": f"已打开报告: {latest_report}"})

    def edit_config(self):
        """编辑配置文件"""
        env_path = os.path.join(PROJ_DIR, ".env")
        if not os.path.exists(env_path):
            messagebox.showinfo("提示", "配置文件不存在")
            return
        
        # 创建配置编辑窗口
        config_window = tk.Toplevel(self.root)
        config_window.title("编辑配置")
        config_window.geometry("600x400")
        config_window.configure(bg="#111118")
        
        text_area = tk.Text(config_window, bg="#0a0a0f", fg="#c8c8d4", font=("Menlo", 12),
                           wrap=tk.WORD, borderwidth=0, highlightthickness=0)
        text_area.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        with open(env_path, 'r', encoding='utf-8') as f:
            text_area.insert(tk.END, f.read())
        
        def save_config():
            with open(env_path, 'w', encoding='utf-8') as f:
                f.write(text_area.get("1.0", tk.END))
            messagebox.showinfo("成功", "配置已保存")
            config_window.destroy()
            self.log_queue.put({"l": "INFO", "m": "配置已更新"})
        
        btn_save = FlatButton(config_window, text="保存", bg="#00e5ff", fg="#0a0a0f",
                            hover_bg="#33eeff", active_bg="#00b3cc",
                            font=("Helvetica", 12), command=save_config)
        btn_save.pack(side=tk.RIGHT, padx=10, pady=10)

    def view_keys(self):
        """查看收割的密钥"""
        loot_path = os.path.join(PROJ_DIR, "loot.json")
        if not os.path.exists(loot_path):
            messagebox.showinfo("提示", "暂无密钥数据")
            return
        
        try:
            with open(loot_path, 'r', encoding='utf-8') as f:
                keys = json.load(f)
        except:
            messagebox.showerror("错误", "无法读取密钥文件")
            return
        
        # 创建密钥查看窗口
        keys_window = tk.Toplevel(self.root)
        keys_window.title(f"收割密钥 - 共{len(keys)}个")
        keys_window.geometry("800x500")
        keys_window.configure(bg="#111118")
        
        # 创建表格
        tree = ttk.Treeview(keys_window, columns=("type", "key", "ip", "port", "source"), show="headings")
        tree.heading("type", text="类型")
        tree.heading("key", text="密钥")
        tree.heading("ip", text="IP")
        tree.heading("port", text="端口")
        tree.heading("source", text="来源")
        
        tree.column("type", width=100)
        tree.column("key", width=300)
        tree.column("ip", width=120)
        tree.column("port", width=60)
        tree.column("source", width=200)
        
        tree.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        # 添加数据
        for k in keys:
            tree.insert("", tk.END, values=(
                k.get('ty', ''),
                k.get('ky', '')[:50] + '...' if len(k.get('ky', '')) > 50 else k.get('ky', ''),
                k.get('ip', ''),
                k.get('pt', ''),
                k.get('src', '')
            ))
        
        # 添加滚动条
        scrollbar = ttk.Scrollbar(keys_window, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

    def cleanup_data(self):
        """清理数据：清理内网IP、清空密钥文件等"""
        if not messagebox.askyesno("确认清理", "确定要清理以下数据吗？\n\n1. 清理targets.txt中的内网IP\n2. 清空loot.json\n3. 清空harvested_keys.txt\n4. 清空state.json"):
            return
        
        try:
            # 1. 清理targets.txt中的内网IP
            targets_path = os.path.join(PROJ_DIR, "targets.txt")
            if os.path.exists(targets_path):
                with open(targets_path, 'r') as f:
                    lines = f.readlines()
                
                # 过滤内网IP
                cleaned_lines = []
                for line in lines:
                    line = line.strip()
                    if not line:
                        continue
                    # 过滤内网IP
                    if line.startswith(('10.', '172.16.', '172.17.', '172.18.', '172.19.', 
                                         '172.20.', '172.21.', '172.22.', '172.23.', '172.24.',
                                         '172.25.', '172.26.', '172.27.', '172.28.', '172.29.',
                                         '172.30.', '172.31.', '192.168.', '127.', '0.', '1.0.', '1.1.')):
                        continue
                    cleaned_lines.append(line + '\n')
                
                with open(targets_path, 'w') as f:
                    f.writelines(cleaned_lines)
                
                removed = len(lines) - len(cleaned_lines)
                self.log_queue.put({"l": "INFO", "m": f"已清理 {removed} 个内网IP"})
            
            # 2. 清空loot.json
            loot_path = os.path.join(PROJ_DIR, "loot.json")
            if os.path.exists(loot_path):
                with open(loot_path, 'w') as f:
                    f.write('[]')
                self.log_queue.put({"l": "INFO", "m": "已清空 loot.json"})
            
            # 3. 清空harvested_keys.txt
            keys_path = os.path.join(PROJ_DIR, "harvested_keys.txt")
            if os.path.exists(keys_path):
                open(keys_path, 'w').close()
                self.log_queue.put({"l": "INFO", "m": "已清空 harvested_keys.txt"})
            
            # 4. 清空state.json
            state_path = os.path.join(PROJ_DIR, "state.json")
            if os.path.exists(state_path):
                open(state_path, 'w').close()
                self.log_queue.put({"l": "INFO", "m": "已清空 state.json"})
            
            # 重置密钥计数
            self.key_count = 0
            self.update_stats()
            
            messagebox.showinfo("清理完成", "数据清理完成！")
            self.log_queue.put({"l": "INFO", "m": "🧹 数据清理完成"})
            
        except Exception as e:
            messagebox.showerror("错误", f"清理失败: {str(e)}")
            self.log_queue.put({"l": "ERROR", "m": f"清理失败: {str(e)}"})

    def _on_closing(self):
        self.harvest_stop = True
        if self.harvest_proc and self.harvest_proc.poll() is None:
            try:
                self.harvest_proc.terminate()
            except: pass
        self.root.destroy()

if __name__ == "__main__":
    root = tk.Tk()
    app = GUIApp(root)
    root.mainloop()