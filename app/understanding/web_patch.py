"""Dashboard integration as a separable patch. Call register(app, require) once from create_app().
Adds: POST /cases/<id>/ai-analyze (Admin/Reviewer, CSRF protected like every POST), GET /api/v1/ai/health,
and a Jinja helper ai_for_case(case_id) used by templates/_ai_insights.html. Nothing here can change a case."""
from __future__ import annotations
import json
from flask import abort, g, jsonify, redirect, request, url_for
from .. import auth
from ..db import audit
from . import store


def register(app, require, done, fail, deny):
    auth.PERMISSIONS.setdefault("ai_analyze", ("Admin", "Reviewer"))
    auth.PERMISSIONS.setdefault("ai_review", ("Admin", "Reviewer"))

    @app.context_processor
    def _ai_ctx():
        def ai_for_case(case_id):
            return {"enabled": store.ai_enabled(), "row": store.latest_for_case(g.con, case_id) if g.get("con") is not None else None}

        def ai_map(rows):
            """Latest stored analysis per listed case, for the Cases list column. Read-only, one query."""
            ids = [r["id"] for r in rows]
            if not store.ai_enabled() or not ids or g.get("con") is None:
                return {}
            q = ",".join("?" * len(ids))
            out = {}
            for r in g.con.execute(f"SELECT e.case_id, e.status, e.review_status, e.result_json FROM email_understanding e WHERE e.case_id IN ({q}) AND e.id=(SELECT MAX(id) FROM email_understanding WHERE case_id=e.case_id)", ids):
                u = json.loads(r["result_json"]) if r["result_json"] else None
                out[r["case_id"]] = {"status": r["status"], "reviewed": r["review_status"] == "REVIEWED_BY_HUMAN",
                                     "urgent": bool(u and u.get("urgency") == "high"), "review": bool(u and u.get("needs_human_review")),
                                     "waiting": bool(u and u.get("waiting_for_response"))}
            return out
        return {"ai_for_case": ai_for_case, "ai_map": ai_map, "ai_on": store.ai_enabled()}

    @app.post("/cases/<int:case_id>/ai-analyze")
    @require("ai_analyze")
    def ai_analyze(case_id):
        back = url_for("case_page", case_id=case_id)
        if g.con.execute("SELECT 1 FROM cases WHERE id=?", (case_id,)).fetchone() is None:
            return deny(404, "Case not found.")
        if not store.ai_enabled():
            return fail("The AI engine is switched off. Core features are unaffected.", back, 409)
        r = store.analyze_case(g.con, case_id, g.user["username"])
        if r["status"] != "ok":
            return fail("The AI analysis failed. The case is unchanged; people can still handle it.", back, 500)
        return done("AI suggestions updated.", back)

    @app.post("/cases/<int:case_id>/ai-review")
    @require("ai_review")
    def ai_review(case_id):
        """Marks the LATEST stored analysis as read by a person. Changes only that row's review_status: no case, deadline,
        assignment or email is touched."""
        back = url_for("case_page", case_id=case_id)
        row = store.latest_for_case(g.con, case_id)
        if row is None or row["status"] != "ok":
            return fail("There is no analysis to mark as reviewed.", back, 409)
        g.con.execute("BEGIN IMMEDIATE")
        try:
            g.con.execute("UPDATE email_understanding SET review_status='REVIEWED_BY_HUMAN' WHERE id=?", (row["id"],))
            audit(g.con, g.user["username"], "ai_analysis_reviewed", str(case_id), f"analysis {row['id']}")
            g.con.execute("COMMIT")
        except Exception:
            g.con.execute("ROLLBACK")
            raise
        return done("Marked as reviewed by a person. This does not change the case.", back)

    @app.get("/api/v1/ai/health")
    @require("view")
    def ai_health():
        return jsonify(store.health())
