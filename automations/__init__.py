"""Jobs for /automate, oldest first. The command offers the newest one.

To change the server, a job is written here and shipped with the bot. The
owner then runs /automate, reads the full list of changes, and confirms.
Older jobs stay in the list so that they can still be undone.
"""

from __future__ import annotations

from automations.english_and_milestones import JOB as ENGLISH_AND_MILESTONES
from automations.logs_and_home_turf import JOB as LOGS_AND_HOME_TURF
from automations.voice_activities import JOB as VOICE_ACTIVITIES
from utils.automation import Job

JOBS: tuple[Job, ...] = (LOGS_AND_HOME_TURF, ENGLISH_AND_MILESTONES, VOICE_ACTIVITIES)


def newest_job() -> Job:
    return JOBS[-1]


def find_job(job_id: str) -> Job | None:
    return next((job for job in JOBS if job.id == job_id), None)
