
import json
import sqlite3
from pathlib import Path
from urllib.parse import urlparse
from http.server import BaseHTTPRequestHandler, HTTPServer

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "monitor.db"
HTML_PATH = BASE_DIR / "dashboard_monitor_maquinas_dinamico.html"
HOST = "127.0.0.1"
PORT = 8765


def db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def fetch_all(sql, params=()):
    conn = db_conn()
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def fetch_one(sql, params=()):
    conn = db_conn()
    try:
        cur = conn.cursor()
        cur.execute(sql, params)
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def build_machines():
    sql = """
    SELECT
        m.id AS maquina_id,
        m.hostname,
        m.ip,
        m.sistema_operacional,
        m.cpu_nucleos,
        m.cpu_threads,
        m.ram_total_gb,
        m.ultima_atualizacao,
        s.id AS snapshot_id,
        s.timestamp,
        s.cpu_total_pct,
        s.ram_usada_pct,
        s.ram_usada_gb,
        s.disco_usado_pct,
        s.disco_livre_gb,
        s.rede_enviado_mb,
        s.rede_recebido_mb,
        s.total_processos
    FROM maquinas m
    LEFT JOIN snapshots_maquina s
      ON s.id = (
          SELECT s2.id
          FROM snapshots_maquina s2
          WHERE s2.maquina_id = m.id
          ORDER BY s2.timestamp DESC
          LIMIT 1
      )
    ORDER BY m.hostname
    """
    rows = fetch_all(sql)

    machines = []
    for row in rows:
        maquina_id = row["maquina_id"]
        history_rows = fetch_all(
            """
            SELECT timestamp, cpu_total_pct, ram_usada_pct
            FROM snapshots_maquina
            WHERE maquina_id = ?
            ORDER BY timestamp DESC
            LIMIT 7
            """,
            (maquina_id,)
        )
        history_rows = list(reversed(history_rows))
        history = {
            "labels": [f"t-{len(history_rows)-i-1}" if i < len(history_rows)-1 else "agora" for i in range(len(history_rows))] or ["agora"],
            "cpu": [round(float(h["cpu_total_pct"] or 0), 1) for h in history_rows] or [0],
            "ram": [round(float(h["ram_usada_pct"] or 0), 1) for h in history_rows] or [0],
        }

        proc_rows = fetch_all(
            """
            SELECT
                pid, nome_app, categoria, script_path, cpu_pct, ram_mb,
                threads, status, tempo_rodando_s
            FROM processos_ativos
            WHERE snapshot_id = ?
            ORDER BY cpu_pct DESC, ram_mb DESC
            """,
            (row["snapshot_id"],)
        ) if row["snapshot_id"] else []

        scripts = []
        apps = []
        for p in proc_rows:
            item = {
                "pid": p["pid"],
                "nome": p["nome_app"],
                "cat": p["categoria"] or "outro",
                "path": p["script_path"] or "",
                "cpu": round(float(p["cpu_pct"] or 0), 1),
                "ram": round(float(p["ram_mb"] or 0), 1),
                "threads": p["threads"] or 0,
                "status": p["status"] or "",
                "uptime": int(float(p["tempo_rodando_s"] or 0)),
            }
            if p["categoria"] == "python_script" or p["script_path"]:
                scripts.append(item)
            if p["categoria"] in ("sap", "browser", "office", "banco_dados", "outro"):
                apps.append(item)

        avg_cpu = round(sum(history["cpu"]) / len(history["cpu"]), 1) if history["cpu"] else 0
        cpu_peak = max(history["cpu"]) if history["cpu"] else 0
        ram_peak = max(history["ram"]) if history["ram"] else 0

        if avg_cpu < 20 and (row["ram_usada_gb"] or 0) < 4:
            aws_instance = "t3.medium"
            aws_reason = "2 vCPU / 4GB — burstável, econômica"
        elif avg_cpu < 50 and (row["ram_usada_gb"] or 0) < 8:
            aws_instance = "t3.large"
            aws_reason = "2 vCPU / 8GB — boa para cargas médias"
        elif (row["ram_usada_gb"] or 0) > 16:
            aws_instance = "r5.xlarge"
            aws_reason = "4 vCPU / 32GB — otimizada para memória"
        elif cpu_peak > 80:
            aws_instance = "c5.xlarge"
            aws_reason = "4 vCPU / 8GB — otimizada para CPU"
        else:
            aws_instance = "m5.large"
            aws_reason = "2 vCPU / 8GB — uso geral"

        machines.append({
            "id": maquina_id,
            "name": row["hostname"],
            "ip": row["ip"] or "-",
            "so": row["sistema_operacional"] or "-",
            "cpu_nucleos": row["cpu_nucleos"] or 0,
            "cpu_threads": row["cpu_threads"] or 0,
            "ram_total": round(float(row["ram_total_gb"] or 0), 1),
            "updated_at": row["timestamp"],
            "snapshot_id": row["snapshot_id"],
            "cpu": round(float(row["cpu_total_pct"] or 0), 1),
            "ram_pct": round(float(row["ram_usada_pct"] or 0), 1),
            "ram_gb": round(float(row["ram_usada_gb"] or 0), 1),
            "disk": round(float(row["disco_usado_pct"] or 0), 1),
            "disk_livre": round(float(row["disco_livre_gb"] or 0), 1),
            "net_sent": round(float(row["rede_enviado_mb"] or 0), 1),
            "net_recv": round(float(row["rede_recebido_mb"] or 0), 1),
            "total_processos": row["total_processos"] or 0,
            "history": history,
            "scripts": scripts[:20],
            "apps": apps[:20],
            "aws": {
                "cpu_media": avg_cpu,
                "cpu_pico": cpu_peak,
                "ram_max_pct": ram_peak,
                "ram_max_gb": round(float(row["ram_usada_gb"] or 0), 1),
                "disk_pct": round(float(row["disco_usado_pct"] or 0), 1),
                "instance": aws_instance,
                "reason": aws_reason,
            }
        })
    return machines


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, code=200, content_type="text/html; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/":
            if not HTML_PATH.exists():
                self._send("Arquivo HTML não encontrado.", 500, "text/plain; charset=utf-8")
                return
            self._send(HTML_PATH.read_text(encoding="utf-8"))
            return

        if path == "/api/machines":
            if not DB_PATH.exists():
                self._send(json.dumps({"error": f"Banco não encontrado: {DB_PATH}"}), 500, "application/json; charset=utf-8")
                return
            try:
                payload = {
                    "machines": build_machines()
                }
                self._send(json.dumps(payload, ensure_ascii=False), 200, "application/json; charset=utf-8")
            except Exception as e:
                self._send(json.dumps({"error": str(e)}), 500, "application/json; charset=utf-8")
            return

        if path == "/health":
            self._send(json.dumps({"ok": True}), 200, "application/json; charset=utf-8")
            return

        self._send("Not found", 404, "text/plain; charset=utf-8")


if __name__ == "__main__":
    print(f"Dashboard disponível em http://{HOST}:{PORT}")
    print(f"Usando banco: {DB_PATH}")
    HTTPServer((HOST, PORT), Handler).serve_forever()
