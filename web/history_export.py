import csv
import io
from datetime import timezone
from zoneinfo import ZoneInfo

from flask import (
    request, render_template, Response,
    stream_with_context
)

MYT = ZoneInfo("Asia/Kuala_Lumpur")
PAGE_SIZE = 25


def register_history_export(app, telemetry):

    def history_pipeline():

        return [
            {
                "$match": {
                    "device_id": "aquareserve-software-sim",
                    "simulated": True,
                    "source": "software_simulator",
                    "command_acks.0": {"$exists": True}
                }
            },
            {
                "$unwind": {
                    "path": "$command_acks",
                    "includeArrayIndex": "ack_index"
                }
            },
            {
                "$match": {
                    "command_acks.command_id": {"$type": "string"}
                }
            },
            {
                "$sort": {
                    "timestamp": -1,
                    "_id": -1,
                    "ack_index": -1
                }
            },
            {
                "$group": {
                    "_id": "$command_acks.command_id",
                    "timestamp": {"$first": "$timestamp"},
                    "ack": {"$first": "$command_acks"}
                }
            },
            {
                "$sort": {
                    "timestamp": -1,
                    "_id": -1
                }
            }
        ]

    def format_time(timestamp):

        if not timestamp:
            return "-"

        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)

        return timestamp.astimezone(MYT).strftime(
            "%Y-%m-%d %H:%M:%S"
        )

    def format_row(record):

        ack = record["ack"]

        labels = {
            "SET_MODE": "Operation mode",
            "SET_PUMP1": "Pump 1",
            "SET_PUMP2": "Pump 2",
            "SET_LID": "Collection lid"
        }

        return {
            "timestamp": format_time(record.get("timestamp")),
            "command_id": ack.get("command_id"),
            "command": labels.get(
                ack.get("command"), ack.get("command")
            ),
            "requested": ack.get("requested_value"),
            "actual": ack.get("actual_value"),
            "status": ack.get("status"),
            "reason": ack.get("reason") or "-"
        }

    @app.route("/control-history")
    def control_history_page():

        page = request.args.get("page", 1, type=int)
        page = max(1, min(page, 100000))

        pipeline = history_pipeline() + [
            {
                "$facet": {
                    "items": [
                        {"$skip": (page - 1) * PAGE_SIZE},
                        {"$limit": PAGE_SIZE}
                    ],
                    "total": [
                        {"$count": "count"}
                    ]
                }
            }
        ]

        result = next(
            telemetry.aggregate(pipeline, allowDiskUse=True),
            {"items": [], "total": []}
        )

        total = (
            result["total"][0]["count"]
            if result["total"] else 0
        )

        total_pages = max(
            1, (total + PAGE_SIZE - 1) // PAGE_SIZE
        )

        return render_template(
            "control_history.html",
            rows=[format_row(r) for r in result["items"]],
            page=page,
            total=total,
            total_pages=total_pages
        )

    def csv_safe(value):

        value = "" if value is None else str(value)

        if value.lstrip().startswith(("=", "+", "-", "@")):
            value = "'" + value

        return value

    @app.route("/api/simulation/commands/export")
    def export_control_history():

        def generate():

            output = io.StringIO()
            writer = csv.writer(output)

            yield "\ufeff"

            writer.writerow([
                "Timestamp (MYT)", "Command ID", "Command",
                "Requested", "Actual", "Status", "Reason"
            ])

            yield output.getvalue()
            output.seek(0)
            output.truncate(0)

            cursor = telemetry.aggregate(
                history_pipeline(),
                allowDiskUse=True
            )

            try:

                for record in cursor:

                    row = format_row(record)

                    writer.writerow([
                        csv_safe(row["timestamp"]),
                        csv_safe(row["command_id"]),
                        csv_safe(row["command"]),
                        csv_safe(row["requested"]),
                        csv_safe(row["actual"]),
                        csv_safe(row["status"]),
                        csv_safe(row["reason"])
                    ])

                    yield output.getvalue()
                    output.seek(0)
                    output.truncate(0)

            finally:
                cursor.close()

        return Response(
            stream_with_context(generate()),
            content_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition":
                    "attachment; filename=AquaReserve_Control_History.csv"
            }
        )
