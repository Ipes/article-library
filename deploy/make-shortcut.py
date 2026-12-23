"""Build the ready-made "Save to library" Shortcut for Safari's share menu, signed so anyone can add it.

    python deploy/make-shortcut.py https://library.qualified-ai.com

Run it on a Mac (signing needs Apple's `shortcuts` tool and an iCloud account). It writes
src/articledb/static/save-to-library.shortcut, and the address it was made for next to it (.url); the
Account page offers the Shortcut when that address is the server's ARTICLEDB_PUBLIC_URL. When the Shortcut is added, it asks for the person's capture token
(an import question), so no token is ever in the file.
"""

import plistlib
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "src/articledb/static/save-to-library.shortcut"
JS = ("completion(JSON.stringify({url: location.href, title: document.title, "
      "html: document.documentElement.outerHTML}));")
PLACEHOLDER = "paste-your-capture-token"


def text(s: str, attachments: dict | None = None) -> dict:
    return {"Value": {"string": s, "attachmentsByRange": attachments or {}},
            "WFSerializationType": "WFTextTokenString"}


def output_of(action_uuid: str, name: str) -> dict:
    return {"Type": "ActionOutput", "OutputUUID": action_uuid, "OutputName": name}


def variable(value: dict) -> dict:
    return {"Value": value, "WFSerializationType": "WFTextTokenAttachment"}


def shortcut(endpoint: str) -> dict:
    token, page, answer = (str(uuid.uuid4()).upper() for _ in range(3))
    actions = [
        {"WFWorkflowActionIdentifier": "is.workflow.actions.gettext",
         "WFWorkflowActionParameters": {"UUID": token, "WFTextActionText": text(PLACEHOLDER)}},
        {"WFWorkflowActionIdentifier": "is.workflow.actions.runjavascriptonwebpage",
         "WFWorkflowActionParameters": {"UUID": page, "WFInput": variable({"Type": "ExtensionInput"}),
                                        "WFJavaScript": text(JS)}},
        {"WFWorkflowActionIdentifier": "is.workflow.actions.downloadurl",
         "WFWorkflowActionParameters": {
             "UUID": answer, "WFURL": endpoint, "WFHTTPMethod": "POST", "ShowHeaders": True,
             "WFHTTPHeaders": {"Value": {"WFDictionaryFieldValueItems": [{
                 "WFItemType": 0, "WFKey": text("Authorization"),
                 "WFValue": text("￼", {"{0, 1}": output_of(token, "Text")})}]},
                 "WFSerializationType": "WFDictionaryFieldValue"},
             "WFHTTPBodyType": "File",
             "WFRequestVariable": variable(output_of(page, "JavaScript Result"))}},
        {"WFWorkflowActionIdentifier": "is.workflow.actions.notification",
         "WFWorkflowActionParameters": {
             "WFNotificationActionTitle": "Save to library",
             "WFNotificationActionBody": text("￼", {"{0, 1}": output_of(answer, "Contents of URL")})}},
    ]
    return {
        "WFWorkflowActions": actions,
        "WFWorkflowImportQuestions": [{
            "ActionIndex": 0, "Category": "Parameter", "ParameterKey": "WFTextActionText",
            "DefaultValue": "",
            "Text": "Paste your capture token. Make one on the library's Account page "
                    "(Saving from your browser) and tap Copy."}],
        "WFWorkflowTypes": ["ActionExtension"],
        "WFWorkflowInputContentItemClasses": ["WFSafariWebPageContentItem"],
        "WFWorkflowHasShortcutInputVariables": True,
        "WFWorkflowOutputContentItemClasses": [],
        "WFQuickActionSurfaces": [],
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863, "WFWorkflowIconGlyphNumber": 59511},
        "WFWorkflowClientVersion": "2302.0.4",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
    }


def main():
    if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        sys.exit(__doc__)
    endpoint = sys.argv[1].rstrip("/") + "/api/capture"
    with tempfile.TemporaryDirectory() as tmp:
        unsigned = Path(tmp) / "Save to library.shortcut"
        unsigned.write_bytes(plistlib.dumps(shortcut(endpoint), fmt=plistlib.FMT_BINARY))
        subprocess.run(["shortcuts", "sign", "--mode", "anyone", "--input", str(unsigned),
                        "--output", str(OUT)], check=True)
    OUT.chmod(0o644)
    OUT.with_suffix(".url").write_text(sys.argv[1].rstrip("/") + "\n")
    print(f"Signed for {endpoint}: {OUT}")


if __name__ == "__main__":
    main()
