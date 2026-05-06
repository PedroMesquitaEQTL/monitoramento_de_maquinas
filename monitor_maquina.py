"""
Monitor de Máquina - Coleta completa de métricas
Salva dados em SQLite para análise posterior e migração AWS
"""

import psutil
import platform
import socket
import sqlite3
import time
import json
from datetime import datetime


# CONFIGURAÇÕES

DB_PATH = "monitor.db"
INTERVALO_SEGUNDOS = 30  # coleta a cada 30s

# Categorias de processos conhecidos
CATEGORIAS = {
    "python_script": ["python.exe", "python3.exe", "pythonw.exe"],
    "sap":           ["saplogon.exe", "sap.exe", "sapgui.exe"],
    "browser":       ["chrome.exe", "firefox.exe", "msedge.exe", "opera.exe"],
    "office":        ["excel.exe", "winword.exe", "powerpnt.exe", "outlook.exe"],
    "sistema":       ["explorer.exe", "svchost.exe", "taskmgr.exe", "lsass.exe"],
    "banco_dados":   ["postgres.exe", "mysqld.exe", "sqlservr.exe", "mongod.exe"],
}

def categorizar_processo(nome: str) -> str:
    nome_lower = nome.lower()
    for categoria, nomes in CATEGORIAS.items():
        if nome_lower in nomes:
            return categoria
    return "outro"

# BANCO DE DADOS
def inicializar_banco(db_path: str):
    conn = sqlite3.connect(db_path)
    c = conn.cursor()

    c.executescript("""
        CREATE TABLE IF NOT EXISTS maquinas (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            hostname            TEXT UNIQUE,
            ip                  TEXT,
            sistema_operacional TEXT,
            cpu_nucleos         INTEGER,
            cpu_threads         INTEGER,
            ram_total_gb        REAL,
            ultima_atualizacao  TEXT
        );

        CREATE TABLE IF NOT EXISTS snapshots_maquina (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            maquina_id          INTEGER,
            timestamp           TEXT,
            cpu_total_pct       REAL,
            ram_usada_pct       REAL,
            ram_usada_gb        REAL,
            disco_usado_pct     REAL,
            disco_livre_gb      REAL,
            rede_enviado_mb     REAL,
            rede_recebido_mb    REAL,
            total_processos     INTEGER,
            FOREIGN KEY (maquina_id) REFERENCES maquinas(id)
        );

        CREATE TABLE IF NOT EXISTS processos_ativos (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            snapshot_id         INTEGER,
            pid                 INTEGER,
            nome_app            TEXT,
            categoria           TEXT,
            script_path         TEXT,
            cpu_pct             REAL,
            ram_mb              REAL,
            threads             INTEGER,
            status              TEXT,
            tempo_rodando_s     REAL,
            FOREIGN KEY (snapshot_id) REFERENCES snapshots_maquina(id)
        );
    """)

    conn.commit()
    return conn

# COLETA DE DADOS
def registrar_maquina(conn: sqlite3.Connection) -> int:
    hostname = socket.gethostname()
    try:
        ip = socket.gethostbyname(hostname)
    except Exception:
        ip = "desconhecido"

    so = f"{platform.system()} {platform.version()}"
    cpu_nucleos = psutil.cpu_count(logical=False) or 0
    cpu_threads = psutil.cpu_count(logical=True) or 0
    ram_total = psutil.virtual_memory().total / 1024**3
    agora = datetime.now().isoformat()

    c = conn.cursor()
    c.execute("""
        INSERT INTO maquinas (hostname, ip, sistema_operacional, cpu_nucleos, cpu_threads, ram_total_gb, ultima_atualizacao)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(hostname) DO UPDATE SET
            ip = excluded.ip,
            ultima_atualizacao = excluded.ultima_atualizacao
    """, (hostname, ip, so, cpu_nucleos, cpu_threads, round(ram_total, 2), agora))
    conn.commit()

    c.execute("SELECT id FROM maquinas WHERE hostname = ?", (hostname,))
    return c.fetchone()[0]

def coletar_snapshot(conn: sqlite3.Connection, maquina_id: int):
    agora = datetime.now().isoformat()

    # Métricas gerais da máquina
    cpu_pct   = psutil.cpu_percent(interval=1)
    mem       = psutil.virtual_memory()
    disco     = psutil.disk_usage("/") if platform.system() != "Windows" else psutil.disk_usage("C:\\")
    rede      = psutil.net_io_counters()
    n_procs   = len(psutil.pids())

    ram_usada_gb  = mem.used / 1024**3
    disco_livre   = disco.free / 1024**3
    enviado_mb    = rede.bytes_sent / 1024**2
    recebido_mb   = rede.bytes_recv / 1024**2

    c = conn.cursor()
    c.execute("""
        INSERT INTO snapshots_maquina
            (maquina_id, timestamp, cpu_total_pct, ram_usada_pct, ram_usada_gb,
             disco_usado_pct, disco_livre_gb, rede_enviado_mb, rede_recebido_mb, total_processos)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        maquina_id, agora,
        round(cpu_pct, 1), round(mem.percent, 1), round(ram_usada_gb, 2),
        round(disco.percent, 1), round(disco_livre, 2),
        round(enviado_mb, 2), round(recebido_mb, 2),
        n_procs
    ))
    snapshot_id = c.lastrowid

    # Coleta de todos os processos ativos
    processos = []
    for proc in psutil.process_iter(["pid", "name", "cmdline", "status", "create_time", "num_threads"]):
        try:
            info      = proc.info
            nome      = info["name"] or ""
            categoria = categorizar_processo(nome)
            cmdline   = info.get("cmdline") or []

            # Caminho do script Python (se for o caso)
            script_path = None
            if categoria == "python_script" and len(cmdline) > 1:
                script_path = cmdline[1] if cmdline[1].endswith(".py") else None

            cpu   = proc.cpu_percent(interval=0.05)
            ram   = proc.memory_info().rss / 1024**2
            uptime = (time.time() - info["create_time"]) if info["create_time"] else 0

            processos.append((
                snapshot_id,
                info["pid"],
                nome,
                categoria,
                script_path,
                round(cpu, 1),
                round(ram, 1),
                info["num_threads"] or 0,
                info["status"],
                round(uptime, 0)
            ))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass

    c.executemany("""
        INSERT INTO processos_ativos
            (snapshot_id, pid, nome_app, categoria, script_path,
             cpu_pct, ram_mb, threads, status, tempo_rodando_s)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, processos)

    conn.commit()

    # Resumo no terminal
    print(f"\n[{agora}] {socket.gethostname()}")
    print(f"  CPU: {cpu_pct}%  |  RAM: {mem.percent}% ({ram_usada_gb:.1f}GB)  |  Disco: {disco.percent}%")

    scripts = [p for p in processos if p[3] == "python_script"]
    apps_relevantes = [p for p in processos if p[3] in ("sap", "browser", "office", "banco_dados")]

    if scripts:
        print(f"  🐍 Scripts Python ({len(scripts)}):")
        for s in scripts:
            label = s[4] or s[1]
            print(f"     PID {s[1]} | {label[:60]} | CPU: {s[5]}% | RAM: {s[6]}MB")

    if apps_relevantes:
        print(f"  📦 Aplicativos ({len(apps_relevantes)}):")
        for a in apps_relevantes:
            print(f"     [{a[3]}] {a[1]} | CPU: {a[5]}% | RAM: {a[6]}MB")

# RELATÓRIO PARA DIMENSIONAMENTO AWS
def gerar_relatorio_aws(conn: sqlite3.Connection, maquina_id: int):
    c = conn.cursor()

    c.execute("""
        SELECT
            AVG(cpu_total_pct), MAX(cpu_total_pct),
            AVG(ram_usada_gb),  MAX(ram_usada_gb),
            AVG(disco_usado_pct)
        FROM snapshots_maquina
        WHERE maquina_id = ?
    """, (maquina_id,))
    row = c.fetchone()
    if not row or row[0] is None:
        print("Dados insuficientes para relatório.")
        return

    cpu_med, cpu_max, ram_med, ram_max, disco_med = row

    c.execute("SELECT ram_total_gb, cpu_nucleos FROM maquinas WHERE id = ?", (maquina_id,))
    maq = c.fetchone()
    ram_total, nucleos = maq

    print("\n" + "="*55)
    print("  RELATÓRIO DE DIMENSIONAMENTO AWS")
    print("="*55)
    print(f"  CPU média: {cpu_med:.1f}%  |  Pico: {cpu_max:.1f}%")
    print(f"  RAM média: {ram_med:.1f}GB  |  Pico: {ram_max:.1f}GB  |  Total: {ram_total:.1f}GB")
    print(f"  Disco médio: {disco_med:.1f}%")
    print()

    # Sugestão de instância EC2
    if cpu_med < 20 and ram_max < 4:
        instancia = "t3.medium (2 vCPU / 4GB) — burstável, econômica"
    elif cpu_med < 50 and ram_max < 8:
        instancia = "t3.large (2 vCPU / 8GB) — boa para cargas médias"
    elif ram_max > 16:
        instancia = "r5.xlarge (4 vCPU / 32GB) — otimizada para memória"
    elif cpu_max > 80:
        instancia = "c5.xlarge (4 vCPU / 8GB) — otimizada para CPU"
    else:
        instancia = "m5.large (2 vCPU / 8GB) — uso geral"

    # print(f"  💡 Instância EC2 sugerida: {instancia}")
    print("="*55)

# LOOP PRINCIPAL
if __name__ == "__main__":
    print("Iniciando monitor... (Ctrl+C para parar)")
    conn = inicializar_banco(DB_PATH)
    maquina_id = registrar_maquina(conn)

    try:
        while True:
            coletar_snapshot(conn, maquina_id)
            time.sleep(INTERVALO_SEGUNDOS)
    except KeyboardInterrupt:
        print("\nMonitor encerrado.")
        gerar_relatorio_aws(conn, maquina_id)
        conn.close()