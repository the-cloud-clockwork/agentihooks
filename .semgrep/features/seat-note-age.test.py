from scripts.inbox import note_age

NOTE = {"maturity": "note", "text": "x"}

# ruleid: feature-seat-note-age
line = f"- {NOTE['maturity']}: {NOTE['text']}"

# ok: feature-seat-note-age
line = f"- {note_age.label(NOTE, 0)}: {NOTE['text']}"
