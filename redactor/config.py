"""Paths and constants. Everything lives under ~/Redact unless REDACT_HOME says otherwise."""
import os

from . import plat

plat.load_env()     # the optional settings file, before anything below reads a setting

HOME = os.path.expanduser(os.environ.get("REDACT_HOME", "~/Redact"))
INPUT = os.path.join(HOME, "input")          # watched: drop files here
OUTPUT = os.path.join(HOME, "output")        # redacted copies + reports: safe to share
ORIGINALS = os.path.join(HOME, "originals")  # originals move here after processing
KEYS = os.path.join(HOME, "keys")            # label -> real value maps: never share
WORK = os.path.join(KEYS, "work")            # scan results waiting for a decision
LOGS = os.path.join(HOME, "logs")

APP = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))     # the checkout
# The local model: any llama.cpp llama-server (OpenAI-compatible, with JSON-schema output).
# If nothing answers at LLAMA, the redactor starts one (server.py), or runs SERVER_SH start.
LLAMA = os.environ.get("REDACT_LLM_URL", "http://127.0.0.1:" + os.environ.get("REDACT_PORT", "8899")).rstrip("/")
SERVER_SH = os.environ.get("REDACT_SERVER_SH", "")
GLINER_MODEL = os.environ.get("REDACT_GLINER", "nvidia/gliner-PII")

DIALOG_TIMEOUT = int(os.environ.get("REDACT_DIALOG_TIMEOUT", "120"))   # then: redact all

# What each label means. The order is the order categories appear in reports and dialogs.
CATEGORIES = {
    "PERSON": "a person's name, or part of one",
    "SSN": "US Social Security number, full or partial",
    "TAX_ID": "EIN, ITIN or other tax ID",
    "ACCOUNT": "bank, loan, policy, member or other account number",
    "CARD": "payment card number, full or partial",
    "ROUTING": "bank routing / transit number",
    "ADDRESS": "street address (with city/state/ZIP when part of it)",
    "PHONE": "phone or fax number",
    "EMAIL": "email address",
    "DOB": "date of birth",
    "ID_NUMBER": "driver's license, passport, state ID, employee or student ID",
    "MEDICAL_ID": "medical record, patient, member or insurance ID",
    "HEALTH": "a specific person's diagnosis, condition or treatment",
    "ORG": "an organization that identifies the person (employer, school, small business)",
    "IP": "IP address",
    "URL": "URL or username tied to a person",
    "VEHICLE": "license plate or VIN",
    "OTHER": "anything else that identifies a specific person",
    "SIGNATURE": "handwritten signature or initials",
    "PHOTO": "photo of a person",
}
VISUAL = {"SIGNATURE", "PHOTO"}


def ensure_dirs():
    for d in (HOME, INPUT, OUTPUT, ORIGINALS, LOGS):
        os.makedirs(d, exist_ok=True)
    for d in (KEYS, WORK):
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)      # on Windows the user profile's own permissions keep it private
