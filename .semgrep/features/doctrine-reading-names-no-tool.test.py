# ruleid: feature-doctrine-tool-names-retired
DOCSTRING = "Read the document with doctrine_read before the first change a rule covers."

# ruleid: feature-doctrine-tool-names-retired
CALL = "mcp__agentihooks__doctrine_lookup"

# ruleid: feature-doctrine-tool-names-retired
NOTE = "doctrine_index lists the ids kept on demand with one line on what each holds"

# ruleid: feature-doctrine-tool-names-retired
BRIEF = "doctrine_brief answers from the three closest documents in at most 400 characters"

# ruleid: feature-doctrine-tool-names-retired
BRIDGE_LIST = "resource_list pages the addresses fifty at a time"

# ruleid: feature-doctrine-tool-names-retired
BRIDGE_READ = "resource_read returns pieces of a document in bounded bytes"

# ruleid: feature-doctrine-tool-names-retired
PROMPT_TOOL = "call prompt_get for a client with no prompt capability"

# ruleid: feature-doctrine-tool-names-retired
PROJECT_RULES = "mcp__agentihooks__project_rules_read"

# ok: feature-doctrine-tool-names-retired
PROJECT_RULE = "Read resource project://rules, then project://rules/<name>; loads_project_rules is a capability."

# ok: feature-doctrine-tool-names-retired
WHOLE = "Read resource doctrine://index, then doctrine://<id>; doctrine_reload still reloads a home."

# ok: feature-doctrine-tool-names-retired
NOT_A_WHOLE_WORD = "doctrine_reader_count stays at zero until the first resource_listing pass"

# ruleid: feature-doctrine-command-spelling-limited
SHELL_READ = "Read one document again when a step needs it: agentihooks doctrine read <id> --home <that home>"

# ruleid: feature-doctrine-command-spelling-limited
SHELL_INDEX = "List them: agentihooks doctrine   index --home <that home>"

# ok: feature-doctrine-command-spelling-limited
RESOURCE_READ = "Read one document again when a step needs it: read resource doctrine://<id>"

# ok: feature-doctrine-command-spelling-limited
STILL_A_COMMAND = "agentihooks doctrine check exits 1 on a planted violation"

# ok: feature-doctrine-command-spelling-limited
PROSE = "The doctrine CLI's read subcommand still exists for a person at a shell."
