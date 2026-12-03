import csv
import io
import sqlite3
import uuid
from datetime import datetime, timezone
from flask import Flask, Response, jsonify, redirect, render_template, request, url_for

app = Flask(__name__)
DB_PATH = "trash-bandicoot.db"


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS food_batches (
                batch_id TEXT PRIMARY KEY,
                facility_name TEXT NOT NULL,
                item_name TEXT NOT NULL,
                storage_mode TEXT NOT NULL,
                status TEXT NOT NULL,
                recipient_org TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS temperature_logs (
                log_id TEXT PRIMARY KEY,
                batch_id TEXT NOT NULL,
                temp_celsius REAL NOT NULL,
                reading_type TEXT NOT NULL,
                within_safe_range INTEGER NOT NULL,
                recorded_by TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paper_plastic (
                id TEXT PRIMARY KEY,
                facility_name TEXT NOT NULL,
                workflow_label TEXT NOT NULL,
                chosen_option TEXT NOT NULL,
                quantity_units INTEGER NOT NULL,
                plastic_grams_est REAL NOT NULL,
                labor_minutes_est REAL NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS cure_incidents (
                incident_id TEXT PRIMARY KEY,
                facility_name TEXT NOT NULL,
                incident_type TEXT NOT NULL,
                notice_sent_at TEXT NOT NULL,
                cure_deadline_days INTEGER NOT NULL DEFAULT 7,
                cure_status TEXT NOT NULL,
                remedy_fund TEXT NOT NULL,
                notes TEXT DEFAULT ''
            );
            """
        )


def is_temp_safe(mode: str, temp_c: float) -> bool:
    if mode == "hot_hold":
        return temp_c >= 57.2  # 135 F
    if mode == "cold_hold":
        return temp_c <= 4.4   # 40 F
    return 10.0 <= temp_c <= 27.0


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


# desktop browser routes

@app.route("/")
def dashboard():
    with get_db() as conn:
        batches = conn.execute(
            "SELECT * FROM food_batches ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
        temp_logs = conn.execute(
            """
            SELECT t.*, b.item_name, b.facility_name
            FROM temperature_logs t
            LEFT JOIN food_batches b ON t.batch_id = b.batch_id
            ORDER BY t.recorded_at DESC LIMIT 50
            """
        ).fetchall()
        tradeoffs = conn.execute(
            "SELECT * FROM paper_plastic ORDER BY recorded_at DESC LIMIT 50"
        ).fetchall()
        incidents = conn.execute(
            "SELECT * FROM cure_incidents ORDER BY notice_sent_at DESC LIMIT 50"
        ).fetchall()

        plastic_totals = conn.execute(
            """
            SELECT chosen_option,
                   SUM(quantity_units) AS total_units,
                   ROUND(SUM(plastic_grams_est), 1) AS total_plastic_g,
                   ROUND(SUM(labor_minutes_est), 1) AS total_labor_m
            FROM paper_plastic
            GROUP BY chosen_option
            """
        ).fetchall()

    return render_template(
        "index.html",
        batches=batches,
        temp_logs=temp_logs,
        tradeoffs=tradeoffs,
        incidents=incidents,
        plastic_totals=plastic_totals,
    )


@app.route("/web/batches", methods=["POST"])
def web_create_batch():
    facility = request.form.get("facility_name", "Facility").strip()
    item_name = request.form.get("item_name", "").strip()
    storage_mode = request.form.get("storage_mode", "hot_hold")
    temp_c = float(request.form.get("temp_celsius", 0))
    recipient = request.form.get("recipient_org", "").strip()

    if item_name:
        batch_id = str(uuid.uuid4())
        safe = is_temp_safe(storage_mode, temp_c)
        status = "surplus_available" if (safe and recipient) else "active"
        now = utc_now()
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO food_batches
                (batch_id, facility_name, item_name, storage_mode, status, recipient_org, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (batch_id, facility, item_name, storage_mode, status, recipient, now),
            )
            conn.execute(
                """
                INSERT INTO temperature_logs
                (log_id, batch_id, temp_celsius, reading_type, within_safe_range, recorded_by, recorded_at)
                VALUES (?, ?, ?, 'prep', ?, 'web_operator', ?)
                """,
                (str(uuid.uuid4()), batch_id, temp_c, 1 if safe else 0, now),
            )
    return redirect(url_for("dashboard"))


@app.route("/web/batches/<batch_id>/route", methods=["POST"])
def web_route_batch(batch_id):
    recipient = request.form.get("recipient_org", "").strip()
    status = request.form.get("status", "routed")
    with get_db() as conn:
        conn.execute(
            "UPDATE food_batches SET status = ?, recipient_org = ? WHERE batch_id = ?",
            (status, recipient, batch_id),
        )
    return redirect(url_for("dashboard"))


@app.route("/web/tradeoffs", methods=["POST"])
def web_create_tradeoff():
    facility = request.form.get("facility_name", "Facility").strip()
    chosen = request.form.get("chosen_option", "")
    units = int(request.form.get("quantity_units", 0))
    labor = float(request.form.get("labor_minutes_est", 0))

    plastic_per_unit = 2.0
    if chosen.startswith("Double Bag"):
        plastic_per_unit = 24.0
    elif chosen.startswith("Individually Wrapped"):
        plastic_per_unit = 14.0
    elif chosen.startswith("30lb Reusable"):
        plastic_per_unit = 3.0

    workflow = (
        "Dry Goods: Bucket vs. Bag"
        if ("Bucket" in chosen or "Bag" in chosen)
        else "Hygiene Supplies"
    )

    if units > 0:
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO paper_plastic
                (id, facility_name, workflow_label, chosen_option, quantity_units, plastic_grams_est, labor_minutes_est, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    facility,
                    workflow,
                    chosen,
                    units,
                    units * plastic_per_unit,
                    labor,
                    utc_now(),
                ),
            )
    return redirect(url_for("dashboard"))


@app.route("/web/incidents", methods=["POST"])
def web_create_incident():
    facility = request.form.get("facility_name", "Facility").strip()
    incident_type = request.form.get("incident_type", "unrouted_safe_surplus")
    remedy_fund = request.form.get("remedy_fund", "public_defender_fund")
    notes = request.form.get("notes", "").strip()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO cure_incidents
            (incident_id, facility_name, incident_type, notice_sent_at, cure_deadline_days, cure_status, remedy_fund, notes)
            VALUES (?, ?, ?, ?, 7, 'noticed', ?, ?)
            """,
            (str(uuid.uuid4()), facility, incident_type, utc_now(), remedy_fund, notes),
        )
    return redirect(url_for("dashboard"))


@app.route("/web/incidents/<incident_id>/status", methods=["POST"])
def web_update_incident(incident_id):
    new_status = request.form.get("cure_status", "curing")
    with get_db() as conn:
        conn.execute(
            "UPDATE cure_incidents SET cure_status = ? WHERE incident_id = ?",
            (new_status, incident_id),
        )
    return redirect(url_for("dashboard"))


@app.route("/export/<table_name>.csv")
def export_csv(table_name):
    allowed = {"food_batches", "temperature_logs", "paper_plastic", "cure_incidents"}
    if table_name not in allowed:
        return "Invalid table", 400

    with get_db() as conn:
        rows = conn.execute(f"SELECT * FROM {table_name}").fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    if rows:
        writer.writerow(rows[0].keys())
        for r in rows:
            writer.writerow(list(r))
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={table_name}.csv"},
    )


# android rest sync endpoints

@app.route("/api/batches", methods=["POST"])
def api_upsert_batch():
    data = request.get_json(force=True)
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO food_batches
            (batch_id, facility_name, item_name, storage_mode, status, recipient_org, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(batch_id) DO UPDATE SET
                status = excluded.status,
                recipient_org = excluded.recipient_org
            """,
            (
                data["batch_id"],
                data["facility_name"],
                data["item_name"],
                data["storage_mode"],
                data["status"],
                data.get("recipient_org", ""),
                data["created_at"],
            ),
        )
    return jsonify({"ok": True})


@app.route("/api/temperature-logs", methods=["POST"])
def api_insert_temp_log():
    data = request.get_json(force=True)
    safe = data.get("within_safe_range", True)
    with get_db() as conn:
        # ignore duplicate log IDs without overwriting existing readings
        conn.execute(
            """
            INSERT OR IGNORE INTO temperature_logs
            (log_id, batch_id, temp_celsius, reading_type, within_safe_range, recorded_by, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["id"],
                data["batch_id"],
                float(data["temp_celsius"]),
                data.get("reading_type", "holding"),
                1 if safe else 0,
                data.get("recorded_by", "field_worker"),
                data["recorded_at"],
            ),
        )
    return jsonify({"ok": True})


@app.route("/api/tradeoffs", methods=["POST"])
def api_insert_tradeoff():
    data = request.get_json(force=True)
    with get_db() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO paper_plastic
            (id, facility_name, workflow_label, chosen_option, quantity_units, plastic_grams_est, labor_minutes_est, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["id"],
                data["facility_name"],
                data["workflow_label"],
                data["chosen_option"],
                int(data["quantity_units"]),
                float(data["plastic_grams_est"]),
                float(data["labor_minutes_est"]),
                data["recorded_at"],
            ),
        )
    return jsonify({"ok": True})


@app.route("/api/incidents", methods=["POST"])
def api_upsert_incident():
    data = request.get_json(force=True)
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO cure_incidents
            (incident_id, facility_name, incident_type, notice_sent_at, cure_deadline_days, cure_status, remedy_fund, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(incident_id) DO UPDATE SET
                cure_status = excluded.cure_status,
                notes = excluded.notes
            """,
            (
                data["incident_id"],
                data["facility_name"],
                data["incident_type"],
                data["notice_sent_at"],
                int(data.get("cure_deadline_days", 7)),
                data["cure_status"],
                data["remedy_fund"],
                data.get("notes", ""),
            ),
        )
    return jsonify({"ok": True})


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=5000, debug=True)
