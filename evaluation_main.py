"""Separate Cloud Run entry point for the owner-only evaluation dashboard."""
from iam_eval.api import create_app

app = create_app()
