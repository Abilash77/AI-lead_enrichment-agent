"""Bounded web job metadata and results for one Uvicorn worker."""

import csv
import io
import json
import sqlite3
from time import time
from typing import Literal
from uuid import uuid4

from .schemas import CompanyIntelligence, Record

Stage = Literal["queued", "crawling", "extracting", "complete", "partial", "failed"]
Status = Literal["queued", "running", "completed", "failed"]


class DomainProgress(Record):
    domain: str
    stage: Stage = "queued"


class Job(Record):
    job_id: str
    status: Status = "queued"
    domains: list[DomainProgress]
    error: str | None = None


class ResultSet(Record):
    source: str
    results: list[CompanyIntelligence]


class JobStore:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    created REAL NOT NULL,
                    state TEXT NOT NULL,
                    results TEXT
                )
            """)
        for (raw,) in self.db.execute("SELECT state FROM jobs WHERE results IS NULL"):
            job = Job.model_validate_json(raw)
            if job.status in {"queued", "running"}:
                self.fail(job, "The service restarted during enrichment. Start a new job.")

    def close(self) -> None:
        self.db.close()

    def create(self, domains: list[str], limit: int) -> Job | None:
        now = time()
        with self.db:
            self.db.execute("DELETE FROM jobs WHERE created < ?", (now - 172800,))
            (count,) = self.db.execute(
                "SELECT COUNT(*) FROM jobs WHERE created >= ?", (now - 86400,),
            ).fetchone()
            if count >= limit:
                return None
            job = Job(job_id=str(uuid4()), domains=[DomainProgress(domain=domain) for domain in domains])
            self.db.execute("INSERT INTO jobs VALUES (?, ?, ?, NULL)",
                            (job.job_id, now, job.model_dump_json()))
        return job

    def put(self, job: Job) -> None:
        with self.db:
            self.db.execute("UPDATE jobs SET state = ? WHERE id = ?", (job.model_dump_json(), job.job_id))

    def get(self, job_id: str) -> Job | None:
        row = self.db.execute(
            "SELECT state FROM jobs WHERE id = ? AND created >= ?", (job_id, time() - 172800),
        ).fetchone()
        return Job.model_validate_json(row[0]) if row else None

    def finish(self, job: Job, result: ResultSet) -> None:
        job.status = "completed"
        with self.db:
            self.db.execute("UPDATE jobs SET state = ?, results = ? WHERE id = ?",
                            (job.model_dump_json(), result.model_dump_json(), job.job_id))

    def fail(self, job: Job, error: str) -> None:
        job.status = "failed"
        job.error = error
        for item in job.domains:
            if item.stage in {"queued", "crawling", "extracting"}:
                item.stage = "failed"
        self.put(job)

    def results(self, job_id: str | None = None) -> ResultSet | None:
        cutoff = time() - 172800
        if job_id is None:
            row = self.db.execute(
                "SELECT results FROM jobs WHERE results IS NOT NULL AND created >= ? "
                "ORDER BY created DESC LIMIT 1", (cutoff,),
            ).fetchone()
        else:
            row = self.db.execute("SELECT results FROM jobs WHERE id = ? AND created >= ?",
                                  (job_id, cutoff)).fetchone()
        return ResultSet.model_validate_json(row[0]) if row and row[0] else None


def csv_export(records: list[CompanyIntelligence]) -> str:
    fields = ("domain", "company_name", "company_overview", "ideal_customer_profile", "target_audience",
              "contact_emails", "leadership_team", "data_confidence_score", "extraction_status",
              "sources", "finding_citations", "missing_information", "errors")
    handle = io.StringIO(newline="")
    writer = csv.writer(handle)
    writer.writerow(fields)
    for record in records:
        values = record.model_dump(mode="json")
        row = []
        for field in fields:
            value = values[field]
            cell = json.dumps(value, ensure_ascii=False) if isinstance(value, list) else (
                "" if value is None else str(value)
            )
            if cell.lstrip().startswith(("=", "+", "-", "@")) or cell.startswith(("\t", "\r", "\n")):
                cell = "'" + cell
            row.append(cell)
        writer.writerow(row)
    return handle.getvalue()
