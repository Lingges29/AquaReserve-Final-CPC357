import os
import json
import time
import secrets
import threading
from pathlib import Path
from datetime import timedelta

from flask import (
    request, session, redirect, url_for,
    render_template, jsonify
)
from werkzeug.security import check_password_hash


def register_authentication(app):

    credential_path = (
        Path(os.environ["CREDENTIALS_DIRECTORY"])
        / "web-auth"
    )

    auth = json.loads(credential_path.read_text())

    app.config.update(
        SECRET_KEY=auth["secret_key"],
        SESSION_COOKIE_NAME="aquareserve_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        SESSION_REFRESH_EACH_REQUEST=False,
        MAX_CONTENT_LENGTH=16384
    )

    attempts = []
    attempt_lock = threading.Lock()

    def valid_csrf(token):
        expected = session.get("csrf_token")

        return (
            isinstance(expected, str)
            and isinstance(token, str)
            and secrets.compare_digest(expected, token)
        )

    @app.before_request
    def require_authentication():

        if request.endpoint in ("login", "static", "health"):
            return None

        if session.get("user") != auth["username"]:

            if request.path.startswith("/api/"):
                return jsonify({
                    "error": "Authentication required"
                }), 401

            return redirect(url_for("login"))

        if request.method in ("POST", "PUT", "PATCH", "DELETE"):

            token = (
                request.headers.get("X-CSRF-Token")
                or request.form.get("csrf_token")
            )

            if not valid_csrf(token):
                return jsonify({
                    "error": "Invalid security token"
                }), 403

    @app.route("/login", methods=["GET", "POST"])
    def login():

        if session.get("user") == auth["username"]:
            return redirect(url_for("dashboard"))

        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)

        error = None
        status = 200

        if request.method == "POST":

            if not valid_csrf(request.form.get("csrf_token")):
                return render_template(
                    "login.html",
                    error="Session expired. Refresh and try again."
                ), 403

            username = request.form.get("username", "")
            password = request.form.get("password", "")

            now = time.monotonic()

            with attempt_lock:

                attempts[:] = [
                    t for t in attempts if now - t < 60
                ]

                limited = len(attempts) >= 5

                if not limited:
                    attempts.append(now)

            if limited:
                error = "Too many attempts. Try again in one minute."
                status = 429

            elif (
                check_password_hash(auth["password_hash"], password)
                and username == auth["username"]
            ):

                with attempt_lock:
                    attempts.clear()

                session.clear()
                session.permanent = True
                session["user"] = auth["username"]
                session["csrf_token"] = secrets.token_urlsafe(32)

                return redirect(url_for("dashboard"))

            else:
                error = "Invalid username or password."
                status = 401

        return render_template("login.html", error=error), status

    @app.route("/logout", methods=["POST"])
    def logout():

        session.clear()

        return redirect(url_for("login"))

    @app.after_request
    def security_headers(response):

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"

        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"

        return response

