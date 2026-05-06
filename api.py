"""
API Flask — Monitor de Máquinas
Serve dados do monitor.db (SQLite) para o dashboard HTML.

Instalar dependências:
    pip install flask flask-cors

Rodar:
    python api.py
"""

from flask import Flask, jsonify
from flask_cors import CORS
import sqlite3
import os

app = Flask(__name__)
CORS(app)

DB_PATH = os.environ.get("DB_PATH", "monitor.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# ──────────────────────────────────────────────
# HELPERS
# ──────────────────────────────────────────────
def query(sql, params=()):
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]


def query_one(sql, params=()):
    with get_conn() as conn:
        row = conn.execute(sql, params).fetchone()
        return dict(row) if row else None


# ──────────────────────────────────────────────
# ROTAS
# ──────────────────────────────────────────────

@app.route("/api/machines")
def list_machines():
    """Lista todas as máquinas cadastradas com último snapshot."""
    machines = query("SELECT * FROM maquinas ORDER BY hostname")
    result = []
    for m in machines:
        snap = query_one(
            "SELECT * FROM snapshots_maquina WHERE maquina_id = ? ORDER BY timestamp DESC LIMIT 1",
            (m["id"],)
        )
        result.append({**m, "last_snapshot": snap})
    return jsonify(result)


@app.route("/api/machines/<int:machine_id>/snapshots")
def machine_snapshots(machine_id):
    """Últimos 20 snapshots de uma máquina (para gráfico de histórico)."""
    snaps = query(
        "SELECT * FROM snapshots_maquina WHERE maquina_id = ? ORDER BY timestamp DESC LIMIT 20",
        (machine_id,)
    )
    return jsonify(list(reversed(snaps)))


@app.route("/api/machines/<int:machine_id>/processes")
def machine_processes(machine_id):
    """Processos do snapshot mais recente de uma máquina."""
    snap = query_one(
        "SELECT id FROM snapshots_maquina WHERE maquina_id = ? ORDER BY timestamp DESC LIMIT 1",
        (machine_id,)
    )
    if not snap:
        return jsonify([])

    procs = query(
        "SELECT * FROM processos_ativos WHERE snapshot_id = ? ORDER BY ram_mb DESC",
        (snap["id"],)
    )
    return jsonify(procs)


@app.route("/api/machines/<int:machine_id>/aws")
def aws_recommendation(machine_id):
    """Recomendação de instância EC2 baseada no histórico coletado."""
    stats = query_one(
        """
        SELECT
            AVG(cpu_total_pct)  AS cpu_avg,
            MAX(cpu_total_pct)  AS cpu_max,
            AVG(ram_usada_gb)   AS ram_avg,
            MAX(ram_usada_gb)   AS ram_max,
            AVG(disco_usado_pct) AS disk_avg
        FROM snapshots_maquina
        WHERE maquina_id = ?
        """,
        (machine_id,)
    )
    machine = query_one("SELECT * FROM maquinas WHERE id = ?", (machine_id,))
    if not stats or not machine or stats["cpu_avg"] is None:
        return jsonify({"error": "Dados insuficientes"}), 404

    cpu_avg = stats["cpu_avg"] or 0
    ram_max = stats["ram_max"] or 0
    ram_total = machine["ram_total_gb"] or 0

    # Lógica de recomendação
    if ram_max > 24:
        instance = "r5.2xlarge"
        desc = "8 vCPU / 64GB — otimizada para memória"
        price = "~$0.504/h"
        reason = f"RAM pico ({ram_max:.1f}GB) exige família memory-optimized."
    elif ram_max > 12:
        instance = "r5.xlarge"
        desc = "4 vCPU / 32GB — otimizada para memória"
        price = "~$0.252/h"
        reason = f"RAM pico ({ram_max:.1f}GB) acima de 12GB."
    elif cpu_avg > 70:
        instance = "c5.xlarge"
        desc = "4 vCPU / 8GB — otimizada para CPU"
        price = "~$0.170/h"
        reason = f"CPU média ({cpu_avg:.0f}%) indica carga computacional alta."
    elif cpu_avg < 20 and ram_max < 4:
        instance = "t3.medium"
        desc = "2 vCPU / 4GB — burstável, econômica"
        price = "~$0.046/h"
        reason = "Carga leve — instância burstável é suficiente e mais econômica."
    elif cpu_avg < 40 and ram_max < 8:
        instance = "t3.large"
        desc = "2 vCPU / 8GB — uso geral leve"
        price = "~$0.083/h"
        reason = f"Carga moderada (CPU ~{cpu_avg:.0f}%, RAM ~{ram_max:.1f}GB)."
    else:
        instance = "m5.large"
        desc = "2 vCPU / 8GB — uso geral balanceado"
        price = "~$0.096/h"
        reason = "Perfil de uso geral sem pico extremo de CPU ou RAM."

    return jsonify({
        "stats": {
            "cpu_avg": round(cpu_avg, 1),
            "cpu_max": round(stats["cpu_max"] or 0, 1),
            "ram_avg": round(stats["ram_avg"] or 0, 1),
            "ram_max": round(ram_max, 1),
            "disk_avg": round(stats["disk_avg"] or 0, 1),
            "ram_total": round(ram_total, 1),
        },
        "recommendation": {
            "instance": instance,
            "description": desc,
            "price": price,
            "reason": reason,
        }
    })


@app.route("/api/summary")
def summary():
    """Resumo geral de todas as máquinas para o painel principal."""
    machines = query("SELECT * FROM maquinas")
    total_machines = len(machines)
    critical = 0
    warning = 0
    total_scripts = 0

    for m in machines:
        snap = query_one(
            "SELECT * FROM snapshots_maquina WHERE maquina_id = ? ORDER BY timestamp DESC LIMIT 1",
            (m["id"],)
        )
        if snap:
            if snap["cpu_total_pct"] >= 85 or snap["ram_usada_pct"] >= 85:
                critical += 1
            elif snap["cpu_total_pct"] >= 60 or snap["ram_usada_pct"] >= 60:
                warning += 1

        procs = query_one(
            """
            SELECT COUNT(*) as cnt FROM processos_ativos pa
            JOIN snapshots_maquina sm ON pa.snapshot_id = sm.id
            WHERE sm.maquina_id = ? AND pa.categoria = 'python_script'
              AND sm.id = (SELECT id FROM snapshots_maquina WHERE maquina_id = ? ORDER BY timestamp DESC LIMIT 1)
            """,
            (m["id"], m["id"])
        )
        total_scripts += (procs["cnt"] if procs else 0)

    return jsonify({
        "total_machines": total_machines,
        "critical": critical,
        "warning": warning,
        "ok": total_machines - critical - warning,
        "total_scripts": total_scripts,
    })


if __name__ == "__main__":
    print("API rodando em http://localhost:5000")
    print(f"Banco: {DB_PATH}")
    app.run(debug=True, port=5000)
