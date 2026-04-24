import os
import random
import re
import sqlite3
import threading
from datetime import datetime, timedelta
import time as t
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, filedialog

import ollama
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg


class SemanticLayer:
    def __init__(self):
        self.dimensions = {}
        self.synonyms = {}
        self.templates = []

    def add_dimension(self, name, sql_column, description, synonyms=None):
        self.dimensions[name] = {
            "column": sql_column,
            "description": description,
            "synonyms": synonyms or []
        }
        for syn in (synonyms or []):
            self.synonyms[syn.lower()] = name

    def add_template(self, name, question_pattern, sql_template, chart_type, description):
        self.templates.append({
            "name": name,
            "pattern": question_pattern,
            "sql": sql_template,
            "chart": chart_type,
            "description": description
        })


class QueryGuard:
    FORBIDDEN_KEYWORDS = ["DROP", "DELETE", "INSERT", "UPDATE", "ALTER", "CREATE", "PRAGMA", "ATTACH"]
    SENSITIVE_FIELDS = ["password", "secret", "token", "credit_card"]

    def __init__(self):
        self.max_rows = 1000

    def is_safe(self, sql_query):
        sql_upper = sql_query.upper()
        for keyword in self.FORBIDDEN_KEYWORDS:
            if re.search(r'\b' + keyword + r'\b', sql_upper):
                return False, f"Запрещённая операция: {keyword}"
        
        for field in self.SENSITIVE_FIELDS:
            if field.upper() in sql_upper:
                return False, f"Попытка доступа к защищённым данным: {field}"
        
        return True, "Запрос безопасен"

    def add_limit(self, sql_query):
        if "LIMIT" not in sql_query.upper():
            return sql_query + f" LIMIT {self.max_rows}"
        return sql_query


class QueryHistory:
    def __init__(self, db_path="query_history.db"):
        self.conn = sqlite3.connect(db_path)
        self.init_db()

    def init_db(self):
        cursor = self.conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS queries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                question TEXT,
                sql_query TEXT,
                explanation TEXT,
                confidence REAL,
                rows_returned INTEGER,
                execution_time REAL
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS saved_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                question TEXT,
                sql_query TEXT,
                chart_type TEXT,
                created_at TEXT
            )
        ''')
        self.conn.commit()

    def add_query(self, question, sql, explanation, confidence, rows, exec_time):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO queries (timestamp, question, sql_query, explanation, confidence, rows_returned, execution_time)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (datetime.now().isoformat(), question, sql, explanation, confidence, rows, exec_time))
        self.conn.commit()

    def save_report(self, name, question, sql, chart_type):
        cursor = self.conn.cursor()
        cursor.execute('''
            INSERT INTO saved_reports (name, question, sql_query, chart_type, created_at)
            VALUES (?, ?, ?, ?, ?)
        ''', (name, question, sql, chart_type, datetime.now().isoformat()))
        self.conn.commit()
        return cursor.lastrowid

    def get_reports(self):
        cursor = self.conn.cursor()
        cursor.execute("SELECT * FROM saved_reports ORDER BY created_at DESC")
        return cursor.fetchall()


class DriveeApp:
    def __init__(self, root):
        self.root = root
        self.root.title("BeaverQuery")
        self.root.geometry("1200x800")
        
        self.current_db_path = None
        self.current_schema = ""
        self.semantic_layer = None
        self.tables = []
        self.table_columns = {}
        self.current_df = None
        self.current_response = None
        
        self.guard = QueryGuard()
        self.history = QueryHistory()
        
        self.create_demo_db()
        self.setup_ui()

    def create_demo_db(self):
        if not os.path.exists('data.db'):
            conn = sqlite3.connect('data.db')
            cursor = conn.cursor()
            
            cursor.execute('''
                CREATE TABLE orders (
                    order_id INTEGER PRIMARY KEY,
                    city TEXT,
                    product_name TEXT,
                    amount REAL,
                    order_date TEXT,
                    status TEXT
                )
            ''')
            
            cities = ['Москва', 'СПБ', 'Казань', 'Сочи', 'Новосибирск']
            products = ['iPhone', 'Samsung', 'Xiaomi', 'MacBook', 'iPad']
            statuses = ['completed', 'cancelled', 'completed', 'completed']
            
            for i in range(1, 50):
                date = datetime.now() - timedelta(days=random.randint(0, 30))
                cursor.execute('''
                    INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)
                ''', (i, random.choice(cities), random.choice(products),
                     random.randint(1000, 100000), date.strftime('%Y-%m-%d'),
                     random.choice(statuses)))
            
            conn.commit()
            conn.close()
            print("[Demo] Создана демо база данных")

    def setup_ui(self):
        frame_top = tk.Frame(self.root)
        frame_top.pack(pady=10, padx=10, fill=tk.X)
        
        tk.Label(frame_top, text="БД:", font=('Arial', 10, 'bold')).pack(side=tk.LEFT)
        
        self.lbl_db = tk.Label(frame_top, text="data.db", fg="green")
        self.lbl_db.pack(side=tk.LEFT, padx=10)
        
        tk.Button(frame_top, text="Выбрать", command=self.select_database,
                 bg="#607D8B", fg="white").pack(side=tk.LEFT, padx=5)
        
        tk.Button(frame_top, text="Схема", command=self.show_schema,
                 bg="#9C27B0", fg="white").pack(side=tk.LEFT, padx=5)
        
        tk.Button(frame_top, text="История", command=self.show_history,
                 bg="#FF9800", fg="white").pack(side=tk.LEFT, padx=5)
        
        tk.Button(frame_top, text="Отчёты", command=self.show_saved_reports,
                 bg="#2196F3", fg="white").pack(side=tk.LEFT, padx=5)
        
        self.load_database('data.db')
        
        ttk.Separator(self.root, orient='horizontal').pack(fill=tk.X, padx=10, pady=5)
        
        frame_input = tk.Frame(self.root)
        frame_input.pack(pady=5, padx=10, fill=tk.X)
        
        tk.Label(frame_input, text="💬 Вопрос:", font=('Arial', 10, 'bold')).pack(anchor=tk.W)
        
        input_frame = tk.Frame(frame_input)
        input_frame.pack(fill=tk.X, pady=5)
        
        self.entry = tk.Entry(input_frame, font=('Arial', 12))
        self.entry.pack(fill=tk.X, side=tk.LEFT, expand=True)
        self.entry.insert(0, "Покажи топ-3 города по отменам за неделю")
        
        examples = [
            "Покажи топ-3 города по отменам",
            "Покажи выручку по дням",
            "Покажи список товаров",
            "Сколько всего отмен?",
            "Топ-5 товаров по продажам"
        ]
        
        self.example_var = tk.StringVar()
        example_menu = ttk.Combobox(input_frame, textvariable=self.example_var, 
                                    values=examples, width=30, state="readonly")
        example_menu.pack(side=tk.RIGHT, padx=(5, 0))
        example_menu.set("Примеры")
        example_menu.bind('<<ComboboxSelected>>', lambda e: self.entry.delete(0, tk.END) or 
                                                        self.entry.insert(0, self.example_var.get()))
        
        btn_frame = tk.Frame(frame_input)
        btn_frame.pack(fill=tk.X, pady=5)
        
        self.btn_ask = tk.Button(btn_frame, text="Спросить", command=self.process_question,
                                bg="#4CAF50", fg="white", font=('Arial', 10, 'bold'), padx=15)
        self.btn_ask.pack(side=tk.LEFT, padx=5)
        
        tk.Button(btn_frame, text="Сохранить отчёт", command=self.save_report_dialog,
                 bg="#2196F3", fg="white", font=('Arial', 10, 'bold'), padx=15).pack(side=tk.LEFT, padx=5)
        
        self.lbl_explain = tk.Label(self.root, text="", font=('Arial', 10, 'italic'), fg="#555")
        self.lbl_explain.pack(pady=5, padx=10, anchor=tk.W)

        tk.Label(self.root, text="SQL:", font=('Arial', 10, 'bold')).pack(anchor=tk.W, padx=10)
        self.text_sql = scrolledtext.ScrolledText(self.root, height=4, font=('Courier', 10))
        self.text_sql.pack(fill=tk.X, padx=10, pady=5)

        paned = tk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        frame_table = tk.Frame(paned)
        paned.add(frame_table, width=450)
        tk.Label(frame_table, text="Результат:", font=('Arial', 10, 'bold')).pack(anchor=tk.W)
        
        self.tree = ttk.Treeview(frame_table)
        self.tree.pack(fill=tk.BOTH, expand=True)
        
        scroll_y = ttk.Scrollbar(frame_table, orient=tk.VERTICAL, command=self.tree.yview)
        scroll_y.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.configure(yscrollcommand=scroll_y.set)

        frame_plot = tk.Frame(paned)
        paned.add(frame_plot, width=600)
        tk.Label(frame_plot, text="График:", font=('Arial', 10, 'bold')).pack(anchor=tk.W)
        
        self.figure = plt.Figure(figsize=(7, 5), dpi=100)
        self.ax = self.figure.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.figure, master=frame_plot)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

    def load_database(self, path):
        try:
            self.current_db_path = path
            result = extract_db_schema(path)

            if len(result) == 4:
                self.current_schema, self.semantic_layer, self.tables, self.table_columns = result
            else:
                raise Exception("Ошибка извлечения схемы")
            
            self.lbl_db.config(text=f"{os.path.basename(path)} ({len(self.tables)} табл.)", fg="green")
        except Exception as e:
            messagebox.showerror("Ошибка", str(e))

    def select_database(self):
        path = filedialog.askopenfilename(filetypes=[("SQLite", "*.db *.sqlite *.sqlite3")])
        if path:
            self.load_database(path)

    def show_schema(self):
        win = tk.Toplevel(self.root)
        win.title("Схема БД")
        win.geometry("700x500")
        
        text = scrolledtext.ScrolledText(win, font=('Courier', 10))
        text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        text.insert(tk.END, self.current_schema)
        text.config(state=tk.DISABLED)

    def show_history(self):
        win = tk.Toplevel(self.root)
        win.title("История запросов")
        win.geometry("900x400")
        
        tree = ttk.Treeview(win, columns=("time", "question", "rows", "confidence", "time_ms"), show='headings')
        tree.heading("time", text="Время")
        tree.heading("question", text="Вопрос")
        tree.heading("rows", text="Строк")
        tree.heading("confidence", text="Уверенность")
        tree.heading("time_ms", text="Время (мс)")
        
        tree.column("time", width=150)
        tree.column("question", width=350)
        tree.column("rows", width=80)
        tree.column("confidence", width=100)
        tree.column("time_ms", width=100)
        
        tree.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        cursor = self.history.conn.cursor()
        cursor.execute("SELECT timestamp, question, rows_returned, confidence, execution_time FROM queries ORDER BY timestamp DESC LIMIT 100")
        for row in cursor.fetchall():
            tree.insert("", "end", values=row)

    def show_saved_reports(self):
        win = tk.Toplevel(self.root)
        win.title("Сохранённые отчёты")
        win.geometry("800x400")
        
        tree = ttk.Treeview(win, columns=("name", "question", "created"), show='headings')
        tree.heading("name", text="Название")
        tree.heading("question", text="Вопрос")
        tree.heading("created", text="Создан")
        
        tree.column("name", width=200)
        tree.column("question", width=400)
        tree.column("created", width=150)
        
        tree.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        for report in self.history.get_reports():
            tree.insert("", "end", values=(report[1], report[2], report[5]))

    def process_question(self):
        question = self.entry.get().strip()
        if not question:
            return
        
        self.btn_ask.config(text="Ollama думает...", state=tk.DISABLED)
        self.lbl_explain.config(text="")
        
        def task():
            try:
                for template in self.semantic_layer.templates:
                    if re.search(template["pattern"], question.lower()):
                        response = {
                            "explanation": f"Я понял тебя так: {template['description']}",
                            "sql": template["sql"],
                            "chart_type": template["chart"],
                            "confidence": 95,
                            "source": "template"
                        }
                        self.root.after(0, lambda: self.display_results(response, question))
                        return

                response = ask_ollama(question, self.current_schema, self.tables, self.table_columns, self.current_db_path)
                self.root.after(0, lambda: self.display_results(response, question))
                
            except Exception as e:
                response = smart_sql_generator(question, self.tables, self.table_columns)
                self.root.after(0, lambda: self.display_results(response, question))
        
        threading.Thread(target=task, daemon=True).start()

    def display_results(self, response, question):
        self.current_response = response
        
        explanation = response.get("explanation", "")
        sql = response.get("sql", "")
        chart_type = response.get("chart_type", "bar")
        confidence = response.get("confidence", 85)
        source = response.get("source", "smart_rules")
        
        confidence_color = "green" if confidence > 70 else "orange"
        self.lbl_explain.config(
            text=f"{explanation} (Уверенность: {confidence}%, Источник: {source})",
            fg=confidence_color
        )
        
        self.text_sql.delete(1.0, tk.END)
        self.text_sql.insert(tk.END, f"-- {explanation}\n-- Уверенность: {confidence}%\n\n{sql}")
        
        safe, msg = self.guard.is_safe(sql)
        if not safe:
            messagebox.showerror("Ошибка безопасности", msg)
            self.btn_ask.config(text="Спросить", state=tk.NORMAL)
            return
        
        sql = self.guard.add_limit(sql)
        
        try:
            start = t.time()
            
            conn = sqlite3.connect(self.current_db_path)
            self.current_df = pd.read_sql_query(sql, conn)
            conn.close()

            self._saved_df = self.current_df.copy()
            
            exec_time = t.time() - start
            
            self.history.add_query(question, sql, explanation, confidence, 
                                  len(self.current_df), exec_time)
            
            self.update_table(self.current_df)
            self.update_chart(self.current_df, chart_type)
            
            toast = tk.Toplevel(self.root)
            toast.overrideredirect(True)
            toast.geometry(f"+{self.root.winfo_x()+50}+{self.root.winfo_y()+50}")
            tk.Label(toast, text=f"{explanation[:100]}...", bg="#4CAF50", fg="white",
                    font=("Arial", 11), padx=20, pady=10).pack()
            toast.after(3000, toast.destroy)
            
        except Exception as e:
            messagebox.showerror("Ошибка SQL", str(e))
        
        self.btn_ask.config(text="Спросить", state=tk.NORMAL)

    def update_table(self, df):
        for item in self.tree.get_children():
            self.tree.delete(item)
        
        if df.empty:
            return
        
        self.tree['columns'] = list(df.columns)
        self.tree['show'] = 'headings'
        
        for col in df.columns:
            self.tree.heading(col, text=col)
            width = min(max(len(str(col)), df[col].astype(str).str.len().max()), 30) * 10
            self.tree.column(col, width=min(width, 200))
        
        for _, row in df.iterrows():
            self.tree.insert("", "end", values=list(row))

    def update_chart(self, df, chart_type):
        self.ax.clear()
        
        if df.empty or len(df.columns) < 2:
            self.ax.text(0.5, 0.5, "Нет данных для графика", ha='center', va='center', fontsize=14)
            self.canvas.draw()
            return
        
        x_col = df.columns[0]
        y_col = df.columns[1]
        
        try:
            if any(word in x_col.lower() for word in ['date', 'дата', 'день']):
                try:
                    df[x_col] = pd.to_datetime(df[x_col])
                    df = df.sort_values(x_col)
                except:
                    pass
            
            if chart_type == "pie" and len(df) <= 8:
                self.ax.pie(df[y_col], labels=df[x_col], autopct='%1.1f%%', startangle=90)
                self.ax.set_title("Распределение", fontsize=14, fontweight='bold')
                
            elif chart_type == "line":
                df = df.sort_values(x_col)
                
                if len(df) > 1:
                    self.ax.plot(range(len(df)), df[y_col], marker='o', linewidth=2, markersize=6)
                else:
                    self.ax.bar(0, df[y_col].iloc[0])

                if len(df) > 10:
                    step = max(1, len(df) // 8)
                    ticks = range(0, len(df), step)
                    labels = [str(df.iloc[i][x_col])[:10] for i in ticks]
                else:
                    ticks = range(len(df))
                    labels = [str(v)[:10] for v in df[x_col]]
                
                self.ax.set_xticks(ticks)
                self.ax.set_xticklabels(labels, rotation=45, ha='right', fontsize=8)
                self.ax.set_title("Динамика", fontsize=14, fontweight='bold')
                self.ax.grid(True, alpha=0.3)
                
            else:
                n = len(df)
                
                if n <= 5:
                    bar_width = 0.4
                elif n <= 10:
                    bar_width = 0.6
                else:
                    bar_width = 0.8

                import numpy as np
                x_pos = np.arange(n)
                bars = self.ax.bar(x_pos, df[y_col], width=bar_width, color='#4CAF50', alpha=0.8)

                labels = [str(v)[:15] for v in df[x_col]]
                self.ax.set_xticks(x_pos)
                self.ax.set_xticklabels(labels, rotation=45, ha='right', fontsize=9)

                for bar in bars:
                    height = bar.get_height()
                    if height > 0:
                        self.ax.text(bar.get_x() + bar.get_width()/2., height + height*0.02,
                                f'{height:,.0f}', ha='center', va='bottom', fontsize=9)
                
                self.ax.set_title("Сравнение", fontsize=14, fontweight='bold')

                self.ax.set_ylim(0, max(df[y_col]) * 1.2)
            
            self.ax.set_ylabel(y_col, fontsize=10)
            self.figure.tight_layout(pad=3.0)
            self.canvas.draw()
            
        except Exception as e:
            print(f"Ошибка графика: {e}")
            self.ax.clear()
            self.ax.text(0.5, 0.5, "Ошибка построения", ha='center', va='center', fontsize=12)
            self.canvas.draw()

    def save_report_dialog(self):
        if not hasattr(self, '_saved_df') or self._saved_df is None or self._saved_df.empty:
            messagebox.showwarning("Нет данных", "Сначала выполните запрос")
            return
        
        dialog = tk.Toplevel(self.root)
        dialog.title("Сохранить отчёт")
        dialog.geometry("400x200")
        
        tk.Label(dialog, text="Название отчёта:", font=('Arial', 10)).pack(pady=10)
        name_entry = tk.Entry(dialog, width=40, font=('Arial', 10))
        name_entry.pack(pady=5)
        name_entry.insert(0, f"Отчёт {datetime.now().strftime('%d.%m.%Y %H-%M')}")
        
        def save():
            name = name_entry.get()
            if not name:
                name = f"Отчёт {datetime.now().strftime('%Y%m%d_%H%M%S')}"
            
            safe_name = name.replace(':', '_').replace('/', '_').replace('\\', '_')
            safe_name = re.sub(r'[<>"|?*]', '_', safe_name)
            
            filename = f"{safe_name}.csv"
            full_path = os.path.join(os.getcwd(), filename)
            
            self._saved_df.to_csv(full_path, index=False, encoding='utf-8-sig')
            
            messagebox.showinfo("Успешно", f"Отчёт сохранён:\n{full_path}\nСтрок: {len(self._saved_df)}")
            dialog.destroy()
        
        tk.Button(dialog, text="Сохранить", command=save,
                bg="#4CAF50", fg="white", font=('Arial', 10, 'bold'), padx=20).pack(pady=20)


def clean_sql(sql_text):
    sql_text = sql_text.replace('\\n', ' ')
    sql_text = sql_text.replace('\n', ' ')
    sql_text = sql_text.replace('\\t', ' ')
    sql_text = sql_text.replace('\t', ' ')
    return ' '.join(sql_text.split()).strip()

def ask_ollama(question, db_schema, tables, table_columns, db_path):
    status_info = ""
    for table in tables:
        for col in table_columns.get(table, []):
            if 'status' in col.lower() or 'статус' in col.lower():
                try:
                    conn = sqlite3.connect(db_path)
                    cursor = conn.cursor()
                    cursor.execute(f"SELECT DISTINCT {col} FROM {table} LIMIT 10")
                    values = [row[0] for row in cursor.fetchall() if row[0]]
                    conn.close()
                    if values:
                        status_info = f"\nДОПУСТИМЫЕ ЗНАЧЕНИЯ {table}.{col}: {values}"
                except:
                    pass
                break
    
    prompt = f"""Ты — SQL-эксперт. Напиши только SQLite-запрос для ответа на вопрос пользователя.

{db_schema}{status_info}

ПРАВИЛА:
1. Возвращай ТОЛЬКО валидный JSON: {{"explanation": "краткое описание", "sql": "SELECT ...", "chart_type": "bar"}}
2. explanation — ОДНО предложение на русском, начиная с "Я понял тебя так:"
3. sql — чистый SQLite запрос БЕЗ переносов строк и БЕЗ markdown
4. chart_type: "line" для графиков по датам, "pie" для долей (до 5 категорий), "bar" для сравнений
5. Используй ТОЛЬКО таблицы и колонки из схемы выше
6. Для статусов используй ТОЛЬКО значения из списка допустимых
7. Для дат: date('now', '-7 days') для недели, date('now', '-30 days') для месяца
8. Для топ-N: добавляй ORDER BY ... DESC LIMIT N
9. ВСЕГДА добавляй LIMIT 1000 если его нет
10. Не используй DATE() если колонка уже в формате даты

ВОПРОС: {question}"""

    try:
        response = ollama.chat(
            model="llama3.2",
            messages=[
                {
                    "role": "system", 
                    "content": "Ты SQL-эксперт. Твой ответ — всегда валидный JSON без текста вне JSON."
                },
                {
                    "role": "user", 
                    "content": prompt
                }
            ],
            options={
                "temperature": 0.1,
                "top_p": 0.9,
                "num_predict": 256
            }
        )
        
        text = response['message']['content'].strip()

        text = re.sub(r'```(?:json)?\s*|\s*```', '', text)
        text = re.sub(r'"\s*\n\s*"', ' ', text)
        text = text.replace('\n', ' ').replace('\\n', ' ').replace('\\t', ' ')

        json_match = re.search(r'\{.*\}', text, re.DOTALL)
        if not json_match:
            return smart_sql_generator(question, tables, table_columns)

        json_str = json_match.group(0)
        json_str = re.sub(r',\s*([}\]])', r'\1', json_str)
        json_str = re.sub(r'([{,])\s*([a-z_]+)\s*:', r'\1"\2":', json_str)
        
        try:
            import json
            result = json.loads(json_str)
        except:
            result = {
                "explanation": extract_field(text, "explanation", "Я понял тебя так: выполняю запрос"),
                "sql": extract_sql_field(text, tables),
                "chart_type": extract_field(text, "chart_type", "bar")
            }

        sql = clean_sql(result.get('sql', ''))

        sql = re.sub(r'DATE\((\w+)\)', r'\1', sql)
        
        replacements = [
            ("'выполненных'", "'completed'"),
            ("'выполненные'", "'completed'"),
            ("'выполнен'", "'completed'"),
            ("'отменённых'", "'cancelled'"),
            ("'отменённые'", "'cancelled'"),
            ("'отменен'", "'cancelled'"),
        ]
        for old, new in replacements:
            sql = sql.replace(old, new)

        if "LIMIT" not in sql.upper():
            sql += " LIMIT 1000"

        result['sql'] = sql
        result['confidence'] = 75
        result['source'] = "ollama"

        expl = result.get('explanation', '')
        if not expl or len(expl) < 10 or 'SELECT' in expl.upper():
            result['explanation'] = "Я понял тебя так: выполняю запрос"
        elif not expl.startswith("Я понял"):
            result['explanation'] = f"Я понял тебя так: {expl}"

        return result
        
    except Exception as e:
        print(f"[Ollama] Ошибка: {e}")
        return smart_sql_generator(question, tables, table_columns)

def extract_field(text, field_name, default):
    match = re.search(rf'"{field_name}"\s*:\s*"([^"]+)"', text)
    return match.group(1) if match else default

def extract_sql_field(text, tables):
    for pattern in [r'"sql"\s*:\s*"(.*?)"\s*,\s*"chart_type"', r'"sql"\s*:\s*"(.*?)"\s*\}']:
        match = re.search(pattern, text, re.DOTALL)
        if match:
            return match.group(1)
    select_match = re.search(r'"sql"\s*:\s*"(SELECT.*?)"', text, re.IGNORECASE | re.DOTALL)
    if select_match:
        return select_match.group(1)
    return f"SELECT * FROM {tables[0] if tables else 'orders'} LIMIT 10"

def smart_sql_generator(user_question, tables, table_columns):
    q_lower = user_question.lower()

    target_table = None
    for table in tables:
        if table.lower() in q_lower:
            target_table = table
            break

    if not target_table:
        if any(word in q_lower for word in ['товар', 'продукт', 'product']):
            for table in tables:
                if any('name' in c.lower() or 'product' in c.lower() for c in table_columns.get(table, [])):
                    target_table = table
                    break
        
        if not target_table and any(word in q_lower for word in ['заказ', 'order', 'сделк', 'отмен', 'продаж', 'выручк']):
            for table in tables:
                if any(w in c.lower() for w in ['status', 'order', 'amount', 'date'] for c in table_columns.get(table, [])):
                    target_table = table
                    break

    if not target_table:
        target_table = tables[0] if tables else None

    if not target_table:
        return {"explanation": "Нет таблиц", "sql": "SELECT 'Нет таблиц' as error", "chart_type": "bar", "confidence": 0, "source": "error"}
    
    columns = table_columns.get(target_table, ['*'])

    if any(word in q_lower for word in ['самый дорогой', 'максимальн', 'наибольш', 'самая дорогая']):
        num_col = next((c for c in columns if any(w in c.lower() for w in ['amount', 'price', 'sum', 'revenue'])), None)
        
        if num_col:
            date_col = next((c for c in columns if 'date' in c.lower()), None)
            if any(word in q_lower for word in ['месяц', 'month']) and date_col:
                sql = f"SELECT MAX({num_col}) as max_value FROM {target_table} WHERE {date_col} >= date('now', '-30 days')"
                explanation = "Я понял тебя так: максимальная сумма за месяц"
            elif any(word in q_lower for word in ['недел', 'week']) and date_col:
                sql = f"SELECT MAX({num_col}) as max_value FROM {target_table} WHERE {date_col} >= date('now', '-7 days')"
                explanation = "Я понял тебя так: максимальная сумма за неделю"
            else:
                sql = f"SELECT MAX({num_col}) as max_value FROM {target_table}"
                explanation = "Я понял тебя так: максимальная сумма за всё время"
        else:
            sql = f"SELECT * FROM {target_table} ORDER BY rowid DESC LIMIT 1"
            explanation = "Я понял тебя так: последняя запись"
        
        return {"explanation": explanation, "sql": clean_sql(sql), "chart_type": "bar", "confidence": 85, "source": "smart_rules"}

    if any(word in q_lower for word in ['выручка', 'сумма', 'продажи']):
        num_col = next((c for c in columns if any(w in c.lower() for w in ['amount', 'price', 'sum', 'revenue'])), None)
        
        if num_col:
            if any(word in q_lower for word in ['город', 'city']):
                city_col = next((c for c in columns if 'city' in c.lower()), columns[0])
                sql = f"SELECT {city_col}, SUM({num_col}) as revenue FROM {target_table} GROUP BY {city_col} ORDER BY revenue DESC"
                explanation = "Я понял тебя так: выручка по городам"
                chart = "bar"
            elif any(word in q_lower for word in ['день', 'дата', 'date', 'недел']):
                date_col = next((c for c in columns if 'date' in c.lower()), columns[0])
                sql = f"SELECT {date_col}, SUM({num_col}) as revenue FROM {target_table} GROUP BY {date_col} ORDER BY {date_col}"
                explanation = "Я понял тебя так: динамика выручки по дням"
                chart = "line"
            else:
                sql = f"SELECT SUM({num_col}) as total_revenue FROM {target_table}"
                explanation = "Я понял тебя так: общая выручка"
                chart = "bar"
        else:
            sql = f"SELECT * FROM {target_table} LIMIT 20"
            explanation = f"Я понял тебя так: данные из {target_table}"
            chart = "bar"
        
        return {"explanation": explanation, "sql": clean_sql(sql), "chart_type": chart, "confidence": 85, "source": "smart_rules"}
    
    elif any(word in q_lower for word in ['топ', 'top']):
        limit_match = re.search(r'топ[-\s]?(\d+)|top[-\s]?(\d+)', q_lower)
        limit = int(limit_match.group(1) or limit_match.group(2)) if limit_match else 5
        
        group_col = next((c for c in columns if any(w in c.lower() for w in ['city', 'город', 'name', 'product'])), columns[0])
        
        if any(word in q_lower for word in ['отмен', 'cancel']):
            status_col = next((c for c in columns if 'status' in c.lower()), None)
            if status_col:
                sql = f"SELECT {group_col}, COUNT(*) as cancellations FROM {target_table} WHERE {status_col} = 'cancelled' GROUP BY {group_col} ORDER BY cancellations DESC LIMIT {limit}"
                explanation = f"Я понял тебя так: топ-{limit} по отменам"
            else:
                sql = f"SELECT {group_col}, COUNT(*) as count FROM {target_table} GROUP BY {group_col} ORDER BY count DESC LIMIT {limit}"
                explanation = f"Я понял тебя так: топ-{limit} по количеству"
        else:
            sql = f"SELECT {group_col}, COUNT(*) as count FROM {target_table} GROUP BY {group_col} ORDER BY count DESC LIMIT {limit}"
            explanation = f"Я понял тебя так: топ-{limit} по {group_col}"
        
        chart = "pie" if limit <= 5 else "bar"
        return {"explanation": explanation, "sql": clean_sql(sql), "chart_type": chart, "confidence": 85, "source": "smart_rules"}
    
    elif any(word in q_lower for word in ['список', 'покажи', 'show', 'select']) and any(word in q_lower for word in ['товар', 'продукт', 'product']):
        name_col = next((c for c in columns if 'name' in c.lower() or 'product' in c.lower()), columns[0])
        sql = f"SELECT DISTINCT {name_col} FROM {target_table} LIMIT 30"
        return {"explanation": "Я понял тебя так: список товаров", "sql": clean_sql(sql), "chart_type": "bar", "confidence": 85, "source": "smart_rules"}
    
    elif any(word in q_lower for word in ['отмен', 'cancel']):
        status_col = next((c for c in columns if 'status' in c.lower()), None)
        if status_col:
            if any(word in q_lower for word in ['город', 'city']):
                city_col = next((c for c in columns if 'city' in c.lower()), columns[0])
                sql = f"SELECT {city_col}, COUNT(*) as cancellations FROM {target_table} WHERE {status_col} = 'cancelled' GROUP BY {city_col} ORDER BY cancellations DESC"
                explanation = "Я понял тебя так: отмены по городам"
            else:
                sql = f"SELECT COUNT(*) as total_cancelled FROM {target_table} WHERE {status_col} = 'cancelled'"
                explanation = "Я понял тебя так: общее количество отмен"
        else:
            sql = f"SELECT * FROM {target_table} LIMIT 20"
            explanation = f"Я понял тебя так: данные из {target_table}"
        
        return {"explanation": explanation, "sql": clean_sql(sql), "chart_type": "bar", "confidence": 85, "source": "smart_rules"}
    
    else:
        sql = f"SELECT * FROM {target_table} LIMIT 20"
        return {"explanation": f"Я понял тебя так: данные из {target_table}", "sql": clean_sql(sql), "chart_type": "bar", "confidence": 60, "source": "smart_rules"}

def extract_db_schema(db_path):
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';")
    tables = [table[0] for table in cursor.fetchall()]
    
    if not tables:
        conn.close()
        return "Нет таблиц в базе данных", SemanticLayer(), [], {}
    
    schema_description = "СТРУКТУРА БАЗЫ ДАННЫХ:\n\n"
    table_columns = {}
    semantic = SemanticLayer()
    
    for table in tables:
        cursor.execute(f"PRAGMA table_info({table});")
        columns = cursor.fetchall()
        table_columns[table] = []
        
        schema_description += f"Таблица: {table}\n   Колонки:\n"
        
        for col in columns:
            col_name = col[1]
            col_type = col[2]
            is_pk = " PRIMARY KEY" if col[5] == 1 else ""
            
            table_columns[table].append(col_name)
            schema_description += f"     - {col_name} ({col_type}{is_pk})\n"
            
            col_lower = col_name.lower()
            
            if any(word in col_lower for word in ['city', 'город']):
                semantic.add_dimension("город", f"{table}.{col_name}", "Город", ["city", "города"])
            elif any(word in col_lower for word in ['name', 'название', 'product', 'товар']):
                semantic.add_dimension("товар", f"{table}.{col_name}", "Название товара", ["product", "товары"])
            elif any(word in col_lower for word in ['date', 'дата']):
                semantic.add_dimension("дата", f"{table}.{col_name}", "Дата", ["date", "период"])
        
        schema_description += "\n"

    city_table = city_col = status_table = status_col = None
    date_table = date_col = amount_table = amount_col = None
    product_table = product_col = None
    
    for table in tables:
        for col in table_columns.get(table, []):
            col_lower = col.lower()
            if 'city' in col_lower or 'город' in col_lower:
                city_table, city_col = table, col
            if 'status' in col_lower or 'статус' in col_lower:
                status_table, status_col = table, col
            if 'date' in col_lower or 'дата' in col_lower:
                date_table, date_col = table, col
            if any(w in col_lower for w in ['amount', 'price', 'sum', 'revenue']):
                amount_table, amount_col = table, col
            if any(w in col_lower for w in ['name', 'product', 'название', 'товар']):
                product_table, product_col = table, col

    if city_col and status_col and status_table:
        if city_table and city_table != status_table:
            join_col = next((c for c in table_columns.get(city_table, []) 
                           if c in table_columns.get(status_table, []) and c not in [city_col, status_col]), None)
            if join_col:
                sql = (f"SELECT {city_table}.{city_col}, COUNT(*) as cancellations "
                       f"FROM {status_table} JOIN {city_table} ON {status_table}.{join_col} = {city_table}.{join_col} "
                       f"WHERE {status_table}.{status_col} = 'cancelled' "
                       f"GROUP BY {city_table}.{city_col} ORDER BY cancellations DESC LIMIT 3")
            else:
                sql = (f"SELECT {city_col}, COUNT(*) as cancellations FROM {status_table} "
                       f"WHERE {status_col} = 'cancelled' GROUP BY {city_col} ORDER BY cancellations DESC LIMIT 3")
        else:
            sql = (f"SELECT {city_col}, COUNT(*) as cancellations FROM {status_table} "
                   f"WHERE {status_col} = 'cancelled' GROUP BY {city_col} ORDER BY cancellations DESC LIMIT 3")
        
        semantic.add_template("Топ городов по отменам", r"топ.*город.*отмен", sql, "pie", "Топ-3 города по отменам")

    if tables:
        target = amount_table or date_table or tables[0]
        d = date_col or next((c for t in tables for c in table_columns.get(t, []) if 'date' in c.lower()), 'order_date')
        a = amount_col or next((c for t in tables for c in table_columns.get(t, []) if any(w in c.lower() for w in ['amount', 'price', 'sum'])), 'amount')
        
        semantic.add_template("Выручка по дням", r"выручк.*(день|дат|недел)",
                            f"SELECT {d}, SUM({a}) as revenue FROM {target} GROUP BY {d} ORDER BY {d}",
                            "line", "Динамика выручки по дням")

    if product_table and product_col:
        semantic.add_template("Список товаров", r"(покажи|список).*товар",
                            f"SELECT DISTINCT {product_col} FROM {product_table} LIMIT 20",
                            "bar", "Список товаров")

    if amount_table and amount_col:
        d = date_col or next((c for t in tables for c in table_columns.get(t, []) if 'date' in c.lower()), None)
        sql = f"SELECT MAX({amount_col}) as max_value FROM {amount_table}"
        if d:
            sql += f" WHERE {d} >= date('now', '-30 days')"
        semantic.add_template("Самая дорогая сделка", r"(сам(ый|ая).*дорог|максимальн).*месяц",
                            sql, "bar", "Максимальная сумма за месяц")

    if status_table and status_col:
        semantic.add_template("Сколько отмен", r"(сколько|всего|общ).*отмен",
                            f"SELECT COUNT(*) as total FROM {status_table} WHERE {status_col} = 'cancelled'",
                            "bar", "Общее количество отмен")
    
    conn.close()
    return schema_description, semantic, tables, table_columns


if __name__ == "__main__":
    root = tk.Tk()
    app = DriveeApp(root)
    root.mainloop()