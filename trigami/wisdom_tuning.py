"""Every number that decides WHEN a lesson is shown and in WHAT ORDER (build 69, package A4, item 90), in one place.

Change a value here and nothing else: no threshold, weight, cap or floor for lesson matching, ranking or showing is written into the
code of wisdom.py, wisdom_index.py or agent.py. The accuracy test (tests/test_build69_wisdom_accuracy.py) and the speed test
(tests/test_build69_wisdom_bench.py) print the numbers these values produce, so a build 70 fix round can change one value and see
the effect.

How a lesson is chosen at a failure, in order (wisdom_index.py):
  1. RELEVANCE. Every lesson gets a confidence between 0 and 1 for this failure (how much of its error signature is in the real error
     text, whether its program is the one that just failed, how many distinctive words they share). Below the floor for the moment
     the lesson is not shown, however popular it is.
  2. BAND. Confidence is cut into bands (BAND_EDGES). A lesson in a higher band is always shown before one in a lower band.
  3. HELPED RATE. Inside a band: the share of its showings that were followed by a successful next step (helped / (helped +
     unhelped)), smoothed, and only counted once it was judged MIN_JUDGED times; a lesson with fewer judged showings gets the neutral
     NEW_LESSON_RATE so a new lesson is not ranked down on one bad luck. Raw "times shown" never enters the order.
  4. Then how recently it helped and whether the software version matches.
"""

from __future__ import annotations

# ---- before the task: the strict pre-search (build 69 round 2, item 90 part 1) -----------------------------------------------------
# Nothing is put in front of the model before the task unless it clearly fits, and then only a PROCEDURE: at most one skill (its steps) and at
# most two lessons. Below these bars NOTHING is added: the system prompt and the first message are byte for byte what they are with learning
# off. There is no general "top lessons" block (PROVEN_BLOCK below); what the user pinned is the user's own choice and stays.
PRELOAD_MAX_SKILLS = 1     # at most this many skills have their steps loaded (skills_retrieve.AUTO_MAX_SKILLS reads this)
PRELOAD_MAX_LESSONS = 2    # at most this many lessons about this kind of job or this machine
PRELOAD_TRIVIAL_WORDS = 4  # a task with fewer distinct words than this ("Reply with exactly: onoff-ok") gets nothing, for skills and lessons alike
ANSWER_TRIVIAL_TOKENS = 5  # the per-question lookup (search_before_answer) gives nothing for a question of fewer than this many plain words ("Reply with exactly:
                           # onoff-ok" is 4); it counts the words as typed, not the distinctive ones, so a short real question ("my copy command freezes when
                           # a file is in use": 2 distinctive words, 10 typed) is still looked up, and the strong-match rule keeps unrelated lessons out
PRELOAD_MIN_TERMS = 3      # a lesson must share this many INFORMATIVE words with the task (words in PRELOAD_NOISE do not count) ...
PRELOAD_MIN_SHARE = 0.10   # ... and at least this share of the task's informative words (a long task that shares three common words is not a fit)
PRELOAD_STRONG_TERMS = 5   # ... except that this many shared informative words fit whatever the length of the task
PRELOAD_OFFER_SKILLS = False  # False: a skill that is not a strong match is NOT offered by name at the start (it used to be: 3 to 5 skills a run, 1 opened)
# words that say nothing about WHAT KIND of job a task is (every task has them); they never count as a shared word at the start of a task
PRELOAD_NOISE = frozenset("""add build call check count every folder give leave list many named new one per read set small tell three
two write make made run use using need work works first last each line lines item items part""".split())
# a lesson that only warns ("never ...", "do not ...", "avoid ...") is shown at the start only when no procedure fits (procedures first)
WARNING_LEADS = ("never ", "don't ", "do not ", "avoid ", "not ", "no ")

# ---- skills: when a skill's steps are loaded instead of offered (A5, item 76). skills_retrieve.py reads these; there is one place to tune.
# search() reports, for each skill, `strength` = how many distinct words of the task it matched (or 5 for its exact name) and `match_terms` = how
# many distinct INFORMATIVE words the task has (build 70: words every task has, PRELOAD_NOISE, are left out before counting and up to 60 words
# are looked at; before, the first 24 words of a long task were nearly all noise, so nothing was ever strong: 0 of 5 runs loaded a skill) and
# `skill_terms` = how many informative words the skill itself has. A match is STRONG (steps loaded) when the skill's exact name is in the task,
# or when it matched at least SKILL_MIN_WORDS words AND either at least SKILL_MIN_SHARE of the task's words (a short task) or at least
# SKILL_MIN_COVER of the skill's own words (a long task that spells out what the skill is about).
SKILL_MIN_WORDS = 4
SKILL_MIN_SHARE = 0.4
SKILL_MIN_COVER = 0.4
# A match below that bar but with at least SKILL_OFFER_MIN_WORDS words is offered as ONE short line for the single best skill (not a list).
SKILL_OFFER_LINE = True
SKILL_OFFER_MIN_WORDS = 3
SKILL_MAX_CHARS = 3000     # about 750 tokens of steps; the body is cut here (the window's own skill_view_chars is a second cap)
SKILL_MIN_CHARS = 600      # less room than this in the run's token budget: nothing is loaded
SKILL_MAX_UNHELPED_LEAD = 2  # a skill that was unhelpful this many more times than helpful is never loaded automatically

# ---- when a lesson may be shown at all: the confidence floors ----------------------------------------------------------------
# Confidence is 0..1 (see wisdom_index.Matcher.score). A lesson below the floor of the moment is never shown.
FLOOR_FAILURE = 0.60   # right after a failed command or tool call (the real error text is in hand)
FLOOR_COMMAND = 0.65   # just before a command that a lesson is about (no error text yet, so a little stricter)
FLOOR_STUCK = 0.50     # the when-stuck steps (the model has failed more than once; a looser fit is worth showing)

# ---- start of the task: the full-text search that feeds the strict pre-search above -------------------------------------------------
START_MIN_TERMS = 3        # the full-text search asks for lessons holding at least this many of the task's words (the PRELOAD_* bars then decide)
PROVEN_BLOCK = False       # False: the constant system-prompt block holds PINNED lessons only (no "top lessons" for every task)

# ---- the confidence formula --------------------------------------------------------------------------------------------------
CONF_SIG_EXACT = 0.70      # the lesson's error signature is inside the real error (or the other way round)
CONF_SIG_PARTIAL = 0.55    # about half of the signature's words are in the real error text
SIG_PARTIAL_COVER = 0.50   # "about half": this share of the signature's words must be in the error text (and at least SIG_MIN_TOKENS words)
SIG_MIN_TOKENS = 2
CONF_PROGRAM = 0.20        # the lesson's program is the program that failed or is about to run
CONF_PROGRAM_ONLY_BASE = 0.30  # a lesson with a program match and no signature match starts here ... (before a command: 0.30 + 0.20 program + 0.05 tool = 0.55,
                           # so one shared word besides the program reaches the 0.65 floor, none does not)
CONF_PER_TERM = 0.10       # ... and gains this much per shared distinctive word (also the text-only path: 0.30 + 0.10 per word)
CONF_TEXT_BASE = 0.30
CONF_TERM_BONUS_MAX = 0.15  # shared words on top of a signature match add at most this much
CONF_TOOL = 0.05           # the lesson names the tool that failed and it is that tool
CONF_TERM_BONUS_PER = 0.05  # each shared word on top of a signature match adds this much (up to CONF_TERM_BONUS_MAX)
BONUS_TOP_N = 6            # only the best this-many signature matches are looked at again for that bonus
SIG_TOKENS_USED = 12       # at most this many of the error text's rarest words are used to find candidates in the index
FIND_LIMIT_FACTOR = 3      # the matcher is asked for this many times the lessons that will be shown (the rest are dropped by the second-lesson rule)
BUILTIN_CONF = {4: 0.85, 3: 0.70, 2: 0.60, 1: 0.50}  # the starter pack has plain triggers: its old match strength (4 error, 3 program, 2 tool, 1 keyword) as a confidence
START_CONF_BASE = 0.50     # a lesson found for the start of a task: shown as 0.50 + 0.10 per shared word (a record only; the fit rule decides)
START_CONF_PER_TERM = 0.10
START_SEARCH_ROWS = 12     # the full-text search for the start of a task looks at this many rows (the bars above then cut it to PRELOAD_MAX_LESSONS)
SIG_SPECIFIC_TOKENS = 4    # a signature with fewer distinct words than this ("permission denied") is not trusted alone ...
SIG_WEAK_MIN_TERMS = 1     # ... the lesson's own words must share at least this many words with the real error as well
SIG_LITERAL_MIN_CHARS = 25  # ... unless the signature is a sentence this long and the real error holds it word for word
WEAK_EVAL_MAX = 60        # at most this many short-signature lessons are checked against their words in one lookup (keeps a huge bank fast)
SECOND_MIN_CONF = 0.85     # a second lesson is shown only when it is at least this confident ...
SECOND_MAX_GAP = 0.15      # ... and within this much of the first (otherwise only the best one is shown)
PROGRAM_MISMATCH = True   # a lesson that names a program (or a tool) is dropped when the failing command is a different one
MIN_SHARED_TERMS_NO_SIG = 3  # a lesson with neither signature nor program needs this many shared distinctive words (the floors above also apply)

# ---- matching by meaning (build 69, W1): lessons with no signature, found by a plain-words match --------------------------------------
# A lesson saved without an error line (typed by the user, or its trigger lost) is matched by words. Two texts that say the same thing in
# different words ("being used by another process" / "the file stays locked") share a CONCEPT: a small fixed table of phrases, no model, looked
# up with plain regular expressions. A concept counts as CONCEPT_WORDS shared words. ONE concept alone never shows a lesson: it needs a second
# concept or at least one shared word as well ("No module named X" must not surface every import lesson).
CONCEPT_WORDS = 3          # one shared concept is worth this many shared words
QUOTED_WORD_VALUE = 2      # a shared word that is quoted in the error ("No module named 'reportlab'") is worth this many words
CONCEPT_MIN_OTHER = 1      # beside a single shared concept: at least this many shared words (or a second concept)
CONCEPT_RESTATING = frozenset("module modul import library librar package install fail broken run test encod decod unicode utf utf8 charset codec lock deni permission timeout timed network dns proxy certificate ssl tls credential password conflict incompatible".split())  # words that only restate a concept: they are not the "other" evidence that a single shared concept needs
CONCEPT_MAX_TEXT = 2000   # characters of an error and of a command looked at for concepts
# A lesson that HAS an error signature normally shows only when its signature is in the real error. When the error is worded differently (another
# language, another tool version), the same error FAMILY can still find it: the lesson and the failure share a concept AND at least this many
# informative words, and the confidence is capped so it never ranks above a lesson whose own signature matched.
CONCEPT_CONTEXT = frozenset({"powershell"})  # concepts that only say WHERE (the shell), not what went wrong: they count only beside a second concept
CONCEPT_SIG_MIN_OTHER = 2
CONCEPT_SIG_MAX_CONF = 0.70
# Each concept is an error FAMILY with three plain regular expressions (lowercase text): what the real ERROR text says (Windows, PowerShell,
# Python, Node, git and a few other-language wordings), what the COMMAND looks like, and what a LESSON's own text says; "" means that side
# never gives the concept. A family is described by how such failures are worded in general, never by one lesson's phrases. Add a family
# only for a kind of failure that people really hit, and check the held-out, blind and real negatives still show nothing.
CONCEPTS = (
    # (name, error text, command, lesson text)
    ("locked",
     r"used by another process|being used by|sharing violation|winerror 32|resource busy|text file busy|\bebusy\b|\betxtbsy\b|database is locked|"
     r"file is locked|is locked by|\bin use\b|lock file|unable to (?:acquire|obtain) (?:the )?lock",
     "",
     r"used by another process|\block(?:ed|s|ing)?\b|sharing violation|winerror 32|resource busy|text file busy|\bebusy\b|\bin use\b|stays open|still open"),
    ("denied",
     r"permission denied|access (?:is )?denied|\beacces\b|\beperm\b|errno 13|operation not permitted|\bforbidden\b|unauthorizedaccess|securityerror|"
     r"pssecurityexception|execution polic|scripts? (?:is|are) disabled|running scripts is disabled|ausfuehrung von skripts|ausführung von skripts|"
     r"ejecucion de scripts|execution de scripts|read-only file system|requires elevation|administrator privileges",
     "",
     r"permission|access denied|denied|forbidden|execution polic|script execution (?:is )?(?:disabled|blocked)|scripts? (?:is |are )?(?:disabled|blocked)|"
     r"blocked by polic|read-only|elevat|administrator"),
    ("missing_module",
     r"no module named|modulenotfounderror|cannot find module|module not found|"
     r"(?:module|assembly|library|package|dll|type)\b[^\n]{0,60}(?:cannot|can't|could not|unable to|not|no se pudo|kann nicht|ne peut pas)[^\n]{0,30}"
     r"(?:found|loaded|load|import|cargar|geladen|charge)|unable to find type|cannot find type|import-module|\.psm1\b|\.psd1\b",
     "",
     r"importable|import fails|absent (?:optional )?modul|missing modul|modul\w* (?:is |are )?(?:absent|missing|not installed|unavailable)|"
     r"library availability|no module named|modulenotfounderror|cannot load|cannot be loaded|fail(?:s)? to load|types? missing|"
     r"unavailable|not installed"),
    ("bundled_check", "", r"\bimport\s+\w+(?:\.\w+)*(?:\s*,\s*\w+){2,}|\b(?:where|which|get-command)\s+\w+(?:\s+\w+){2,}$",
     r"guessed list|list of (?:modules|libraries|tools)|several (?:modules|libraries|tools|commands)|all at once|in one (?:command|check)|one absent|one missing"),
    ("command_not_found",
     r"command not found|is not recognized as|not recognized as the name|term '[^'\w]{1,3}' is not recognized|not on (?:the )?path|"
     r"executable[^\n]{0,20}not found|enoent[^\n]{0,30}spawn|spawn[^\n]{0,30}enoent|cannot find the file specified|no such command|unknown command",
     "",
     r"command not found|not recognized|not on (?:the )?path|path (?:is )?missing|executable (?:is )?(?:missing|not found)|no such command"),
    ("port_in_use",
     r"address already in use|\beaddrinuse\b|port \d+ is (?:already )?in use|only one usage of each socket address|errno 98|errno 10048|"
     r"port is already allocated|address in use",
     "",
     r"port (?:is )?(?:already )?(?:in use|taken|busy|occupied)|address already in use|\beaddrinuse\b|port conflict"),
    ("path_not_found",
     r"no such file or directory|cannot find path|cannot find the (?:path|file)|path[^\n]{0,40}(?:does not exist|not found)|file not found|"
     r"filenotfounderror|\benoent\b|errno 2\b|system cannot find|could not find (?:a |the )?(?:file|path|part of the path)|not a directory",
     "",
     r"file (?:is |are )?(?:missing|not found)|no such file|path (?:does not exist|not found|missing)|wrong (?:path|folder|directory)|relative path|"
     r"working directory|cannot find (?:the )?(?:file|path)"),
    ("encoding",
     r"unicodedecodeerror|unicodeencodeerror|codec can't|can't (?:de|en)code|invalid (?:start )?byte|invalid utf|charmap|illegal multibyte|mojibake|"
     r"not well-formed|invalid token|xmlsyntaxerror|reference to invalid character|malformed (?:utf|input)|bad character",
     "",
     r"encod|decod|unicode|utf-?8|charset|mojibake|escap(?:e|es|ed|ing)\b|sanitiz|special characters|ampersand|well-formed|invalid xml|markup"),
    ("timeout",
     r"timed out|timeout|time out|deadline exceeded|\betimedout\b|took too long|\besockettimedout\b|\b504\b|gateway time",
     "",
     r"timeout|timed out|times out|\bhangs?\b|\bhung\b|too long|\bstalls?\b|\bfreez|never (?:finish|return)|waits? forever"),
    ("network",
     r"getaddrinfo|name or service not known|nodename nor servname|temporary failure in name resolution|could not resolve host|"
     r"connection (?:refused|reset|aborted)|\beconnrefused\b|\beconnreset\b|\benotfound\b|network is unreachable|no route to host|ssl[: ]|\btls\b|"
     r"certificate|handshake|proxy|connectionerror|max retries exceeded|name resolution|\bdns\b",
     "",
     r"network|\bdns\b|offline|proxy|certificate|\bssl\b|\btls\b|firewall|connection (?:refused|reset|fails?|drops?)|unreachable|internet|\bvpn\b"),
    ("auth",
     r"authentication failed|authentication required|auth(?:entication)? error|invalid (?:credentials|token|api key|password)|bad credentials|"
     r"could not read (?:username|password)|terminal prompts disabled|publickey|\b401\b|\bunauthorized\b|invalid_api_key|incorrect api key|login failed|"
     r"access token|token (?:has )?expired|not logged in|please log ?in|credentials?",
     "",
     r"credential|password|log ?in|sign ?in|\btoken\b|api key|authenticat|unauthorized|ssh key|publickey"),
    ("resources",
     r"out of memory|memoryerror|cannot allocate memory|\benomem\b|heap out of memory|javascript heap|no space left|disk full|\benospc\b|"
     r"not enough (?:space|memory|storage)|insufficient (?:memory|disk|storage)|quota exceeded|errno 28|\bsigkill\b|exit code 137|\boom\b",
     "",
     r"out of memory|\boom\b|memory (?:error|limit|pressure|exhaust)|(?:disk|storage) (?:space|full)|no space|not enough (?:memory|space|ram)|"
     r"runs? out of (?:memory|space|disk|ram)"),
    ("version_conflict",
     r"version conflict|dependency conflict|conflicting dependencies|could not find a version that satisfies|no matching distribution|"
     r"\beresolve\b|unmet (?:peer )?dependenc|peer dep|version[^\n]{0,30}(?:mismatch|not supported)|requires python|not compatible|incompatible with|"
     r"no longer supported|requires [^\n]{0,40} but [^\n]{0,40}(?:is installed|you have)",
     "",
     r"version (?:conflict|mismatch)|incompatib|dependency conflict|conflicting|too old|too new|older version|pinned? (?:the )?version|compatib"),
    ("undefined_name",
     r"no (?:filter|function|endpoint) named|is not defined|nameerror|undefined|could not build url|builderror|templateassertionerror|"
     r"no such (?:filter|function|endpoint)|unknown (?:filter|function|option|endpoint)|not registered",
     "",
     r"never defined|not defined|undefined|missing (?:filters?|functions?|endpoints?|routes?)|unknown name|renamed (?:route|endpoint|function)|misnamed"),
    ("wrong_attribute",
     r"has no attribute|no attribute|attributeerror|no such (?:attribute|method)|object is not (?:callable|subscriptable)",
     "",
     r"no such (?:attribute|method)|no attribute|wrong (?:method|attribute|call)|not a method|has no (?:method|attribute)"),
    ("syntax",
     r"statement separator|invalidendofline|syntax ?error|is not a valid statement|"
     r"anweisungstrennzeichen|separador de instrucciones|separateur d'instruction|token ['\"]?(?:&&|\|\|)|unexpected end of|unterminated|missing terminator",
     r"&&",
     r"&&|chain operator|statement separator|bash-style|syntax|parse(?:s|d)?\b|joining (?:several|multiple) (?:shell )?commands"),
    ("empty_variable",
     r"unexpected token '\$|cannot bind argument to parameter[^\n]{0,40}because it is null|term '[^'\w]{1,3}' is not recognized|bad substitution|unbound variable",
     "",
     r"\$ variables?|variables? (?:get |are )?stripped|dollar (?:sign|variable)s?|quot(?:e|ing) (?:marks?|problems?)|shell (?:eats|expands|strips)|inline (?:script|one-liner|powershell)"),
    ("powershell", r"parsererror|parentcontainserrorrecord|categoryinfo|fullyqualifiederrorid|invalidendofline",
     r"\b(?:get|set)-content|\s-replace|\b(?:powershell|pwsh)\b|\b(?:compress|expand)-archive|\b(?:get|set|new|add|remove|import|invoke|select|start|stop|test|write)-[a-z]+\b",
     r"\bpowershell\b|\bcmdlet\b"),
    ("tests", "", r"\bpy\.?test\b|\bunittest\b|\bnpm (?:run )?test\b", r"\bpy\.?test\b|\bunit ?tests?\b|\btests?\b|\btesting\b"),
)

# words that say nothing about WHAT went wrong: they never count as a shared word
GENERIC_TERMS = frozenset("""error errors failed failure fail fails failing exception exit code line lines command commands file files
cannot unable invalid found not none null true false warning info trace traceback call calls step steps run running ran result results
output input text value values name names path paths type types object data message problem issue works work fix tool shell""".split())

# ---- how many are shown and how big -----------------------------------------------------------------------------------------
FAILURE_MAX_LESSONS = 2    # at a failure: the best 1 to 2 matches
COMMAND_MAX_LESSONS = 2    # before a command
STUCK_MAX_LESSONS = 2
MOMENT_LINE_CHARS = 300    # one lesson's line in a moment note

# ---- ranking: what helped ---------------------------------------------------------------------------------------------------
BAND_EDGES = (0.85, 0.70, 0.60)   # confidence cut points: a higher band always comes first
RATE_PRIOR_HELPED = 1.0    # smoothing: the rate is (helped + 1) / (judged + 2)
RATE_PRIOR_JUDGED = 2.0
MIN_JUDGED = 3             # a helped rate counts only after this many judged showings (helped + unhelped)
NEW_LESSON_RATE = 0.60     # what a lesson with fewer judged showings is ranked as (a little above the middle: new lessons get a fair try)
RECENT_HELP_DAYS = 30.0    # help within this many days counts as recent
RECENT_HELP_BONUS = 0.05
VERSION_MATCH_BONUS = 0.05  # the lesson names a software version and the run has the same one
FAMILY_MIN_JUDGED = 3      # a model family's own counts replace the global ones after this many judged showings in that family

# ---- lessons that keep not helping (item 70) --------------------------------------------------------------------------------
FLAG_MIN_JUDGED = 3        # judged showings before a lesson can be flagged
FLAG_MIN_UNHELPED = 3      # did-not-help marks before a lesson can be flagged
FLAG_MAX_RATE = 0.34       # flagged when helped / judged is at or under this
# A flagged lesson is not shown until the user rewrites it (editing resets the marks) or restores it on the Wisdom page.

# ---- the Wisdom page "cleanup" marks ----------------------------------------------------------------------------------------
NEVER_USED_DAYS = 14.0     # never shown and older than this: marked "Never used"
UNHELPFUL_MIN_JUDGED = 3   # judged at least this many times and helped at most FLAG_MAX_RATE of them: marked "Did not help"

# ---- speed: the budget the tests hold the lookup to ----------------------------------------------------------------------------
LOOKUP_BUDGET_MS = {2000: 50.0, 50000: 200.0}   # per lookup, warm, no model call, no database write
STAMP_TTL_S = 1.0                # a run looks at the lesson table for changes at most this often (about once per step)
HELD_TTL_S = 5.0                 # a run asks the tripwire which lessons are held back at most this often (it checks the whole table)
ACTIVE_TTL_S = 10.0              # a run reads the Wisdom on/off switch at most this often (switching it off takes effect within this many seconds)
INDEX_MAX_POSTINGS_SHARE = 0.30  # a signature word that is in more than this share of the lessons is not used to find candidates
INDEX_MAX_POSTINGS = 6000        # ... and never a posting list longer than this
FTS_MAX_TERMS = 8                # most words sent to the full-text search for one lookup
FTS_MAX_ROWS = 40                # most rows it returns
FTS_SKIP_WHEN_CONF = 0.90        # the full-text search is skipped when the index already found this many good lessons ...
FTS_SKIP_WHEN_COUNT = 2          # ... this confident

# ---- per-run records ----------------------------------------------------------------------------------------------------------
RECORD_PER_RUN = 60        # most per-run records kept for one run
RECORD_KEEP = 20000        # most records kept in all (the newest)
RECORD_WHENS = ("start", "command", "failure", "stuck")   # when a lesson was put in front of the model

# ---- the repair of old triggers (item 66) -------------------------------------------------------------------------------------
HARNESS_SIG_PREFIX = "harness note"   # an old trigger signature that starts with this is the harness's own note, not an error
# well-known programs a repaired trigger may take from a lesson's own words; words that are also ordinary nouns (zip, tar, make, go, reg, gem)
# and the shells (powershell, python, cmd, bash: the harness never saves those as a program) are left out
KNOWN_PROGRAMS = frozenset("""pip pip3 git npm npx node yarn pnpm pytest robocopy xcopy dotnet cargo rustc docker kubectl gradle mvn cmake gcc clang
curl wget ssh scp ffmpeg winget choco sqlite3 msbuild msiexec netsh schtasks certutil openssl ruby composer terraform""".split())
