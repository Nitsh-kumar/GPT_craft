"""Facts about the user: found with fixed rules, stored, ranked and added to later chats.

Nothing is saved from a message that seems to contain a secret (see `_has_secret`). Fixed rules
cannot catch every secret. Not caught:
- a secret that is not called one and looks like ordinary words or a number of up to three digits
  ("remember that I use plumtree for the bank", "my locker opens with 482")
- a name for it that is badly misspelled, or in a language that is not listed
- a secret named in another message ("my password is the word I gave you earlier")
- anything that the user adds by hand: `add_memory` does not check
"""
import re
import unicodedata
from typing import List, Dict, Optional
from sqlalchemy.orm import Session
from app.db.crud_memory import MemoryCRUD
from app.db.models import UserPreferences, UserMemory
from app.schemas.memory import MemoryCategory

STOP_WORDS = {
    "a", "an", "the", "and", "or", "in", "on", "at", "to", "for", "with", "by", "of",
    "is", "are", "was", "were", "be", "been", "have", "has", "had", "do", "does", "did",
    "can", "could", "should", "would", "may", "might", "must", "it", "this", "that",
    "these", "those", "i", "you", "he", "she", "we", "they", "me", "him", "her", "us",
    "them", "what", "which", "who", "whom", "how", "when", "where", "why", "just", "so",
}

TECH_KEYWORDS = {
    "python", "javascript", "typescript", "react", "vite", "vue", "angular", "node",
    "fastapi", "django", "flask", "docker", "kubernetes", "postgres", "sqlite",
    "sql", "tailwind", "css", "html", "api", "database", "git", "github", "aws",
    "frontend", "backend", "fullstack", "architecture", "microservice", "testing",
    "apis", "databases", "frontends", "backends", "microservices",
    "postgresql", "mysql", "graphql", "reactjs", "nodejs",
}

# --- What becomes a memory -------------------------------------------------
# A missed fact costs less than a wrong one. Every rule starts at the beginning of a
# sentence, so "she told me to remember ..." and "how do I remember ..." never match.

LONGEST_PARAGRAPH = 800  # Longer paragraphs are most likely pasted.


def _rule(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


CODE_BLOCK = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
BLANK_LINE = re.compile(r"\n[ \t]*\n")
SENTENCE = re.compile(r"(?P<body>[^\n]+?)(?P<end>[.!?]+(?=\s|$)|$)", re.MULTILINE)
QUOTE = re.compile(r"\"[^\"]*(?:\"|\Z)|(?<!\w)'[^\n]+?'(?!\w)")
QUOTE_MARK = "\0"

# Words that may come before a statement or a request: "Hi, ...", "Also, ...".
LEAD = (r"(?:(?:hi|hey|hello|thanks|thank you|ok|okay|also|and|so|oh|well|actually|btw|by the way|fyi|"
        r"cool|great|for future reference|from now on)\b[\s,-]*){0,3}")
ASK = r"(?:(?:please|pls|plz|kindly|just|always)\s+){0,2}"
POLITE_QUESTION = r"(?:can|could|would)\s+(?:you|u)\s+"
REMEMBER = (r"(?:rem[em]{0,4}ber|(?:keep|bear)\s+in\s+mind|make\s+a\s+note|note(?=\s+that\s+(?:i|my|we|our)\b)|"
            r"(?:don'?t|do\s+not)\s+forget)")
REQUEST = _rule(rf"{LEAD}(?P<question>{ASK}{POLITE_QUESTION})?(?:i(?:'d|\s+would)\s+like\s+(?:you|u)\s+to\s+)?{ASK}"
                rf"{REMEMBER}(?:\s*,)?\s*(?P<that>(?:this\s*)?:\s*(?:that\s+)?|that\s+)?(?P<fact>.+)")

# What the user may ask to have remembered. After "that", most openings can only start a
# statement. "that restaurant we liked" and "my name" are no statements: they have no verb.
VERB = (r"\b(?:is|are|was|were|am|has|have|had|can|can't|will|won't|must|should|do|does|don't|doesn't|"
        r"isn't|aren't|needs?|uses?|runs?|works?|lives?|starts?|ends?|likes?|loves?|prefers?|returns?|means?)\b")
ABOUT_USER = _rule(rf"(?:i|we|i'?m|we're|i'?ve|we've|i'd|i'll)\s|(?:my|our)\s.*{VERB}")
CLAUSE = _rule(r"(?:my|our|the|a|an|all|every|there|he|she|it|they|you|his|her|their|your)\s+\S+\s+\S"
               rf"|(?-i:[A-Z]).*{VERB}|\w+\s+(?:is|are|has|have|can|must|should|needs?)\s")

ROLE = (r"(?:developer|engineer|programmer|designer|architect|scientist|researcher|analyst|manager|teacher|"
        r"professor|lecturer|tutor|student|beginner|nurse|doctor|surgeon|paramedic|lawyer|accountant|"
        r"consultant|contractor|freelancer|founder|writer|author|editor|translator|photographer|musician|"
        r"painter|chef|baker|farmer|driver|pilot|plumber|carpenter|parent|mother|father|carer|owner|"
        r"\w{2,}ist|\w{3,}ian)(?![\w'])")
VAGUE = r"(?:bit|little|lot|huge|big|total|mess|disaster|nightmare|failure|joke|few|week|month|day)\b"
TECH = "|".join(sorted(TECH_KEYWORDS))

STATEMENTS: List[tuple[re.Pattern[str], MemoryCategory]] = [
    (_rule(rf"{LEAD}(?P<fact>{pattern}.*)"), category)
    for pattern, category in [
        (r"i\s+(?:(?:really|generally|usually|always|much)\s+)?prefer\s+"
         r"(?!(?:not|this|that|these|those|it|your|option|if|the\s+(?:first|second|third|last|latter|former|other))\b)\w",
         "preference"),
        (rf"my\s+(?:tech\s+)?stack\s+is\s+(?:(?:mostly|mainly|currently|a|the)\s+)*(?:(?:{TECH})\b|(?-i:[A-Z]))",
         "tech_stack"),
        # Not "I'm a ...": in practice that is too often a role, a quote or a text to improve.
        (rf"i\s+am\s+an?\s+(?!{VAGUE})(?:[\w-]+\s+){{0,3}}?{ROLE}", "tech_stack"),
        (r"i\s+work\s+as\s+an?\s+\w", "tech_stack"),
        (rf"my\s+project(?:'s)?\s+(?:name\s+is|is\s+(?:called|named|an?\s+(?!{VAGUE})))\s*\w", "project"),
        (rf"(?:i\s+am|i'm)\s+building\s+(?:an?|my|our)\s+(?!{VAGUE})\w", "project"),
        (r"i\s+build\s+(?:[\w-]+\s+){0,3}(?:apps|websites|sites|games|tools|software|robots|services|systems|products)\b",
         "project"),
    ]
]

# "... and tell me about X" is the next request, not part of the fact.
NEXT_REQUEST = _rule(r",?\s+(?:and|then|so)\s+(?:please\s+|then\s+|now\s+)?"
                     r"(?:tell\s+me|show\s+me|give\s+me|help\s+me|explain|can\s+you|could\s+you|what|how)\b.*"
                     r"|,?\s+(?:please|thanks|thank\s+you|ok|okay)$")

ROLE_PLAY = _rule(r"you(?:'re|\s+are)\s+(?:an?|the)\b")
CONDITION = _rule(r"\b(?:if|unless|whether|suppose|assuming)\b")
REPORTED = _rule(r"\b(?:told|said|says|asked|mentioned|wrote|writes)\b")
TITLE = _rule(r"\b(?:song|lyrics|album|movie|film|book|novel|poem|episode)\b")
MOMENTARY = _rule(r"\b(?:today|tonight|right\s+now|for\s+now|this\s+time|in\s+this\s+case|fails?|failing|broken|"
                  r"crash(?:es|ing)?|errors?|stuck|in\s+(?:this|the|my)\s+(?:story|game|scenario|novel|dream))\b")

# "don't remember this", "please don't save that", but not "I don't remember the syntax".
OPT_OUT = _rule(r"(?:^|[.!?,;:\n]|\b(?:please|but|and|just|so)\b)\s*(?:(?:don't|do\s+not|never|no\s+need\s+to)\s+"
                r"(?:\w+\s+)?(?:remember|save|store|memori[sz]e|record)|forget\s+(?:this|that|what\s+i))\b")

# In a message like this, statements are text to work on or a role to play.
OTHER_VOICE = _rule(r"\b(?:translate|proofread|rewrite|rephrase|reword|paraphrase|summari[sz]e|polish|shorten|"
                    r"grammar|spelling|pretend|imagine|role-?play|act\s+as|suppose|let's\s+say|"
                    r"how\s+(?:do|would|can|could|should)\s+(?:i|you|we)\s+(?:say|write|phrase|word|put)|"
                    r"(?:improve|correct|edit|check|review)\s+(?:this|my)|sounds?\s+(?:\w+\s+)?(?:natural|good|better|ok|okay|right|professional))\b"
                    r"|^\s*dear\s")

# Names of secrets. Long ones may contain typing errors, short ones must match exactly.
SECRET_NAMES_WITH_TYPOS = (
    "password", "passphrase", "passcode", "credential", "credentials", "secret",
    "passwort", "kennwort", "contrasena", "wachtwoord", "losenord", "adgangskode",
)
SECRET_NAMES = {
    "pass", "passes", "passwd", "pwd", "pswd", "psw", "pw", "pin", "pins", "otp", "totp", "mfa", "cvv", "cvc", "ssn",
    "iban", "login", "logins", "logon", "token", "tokens", "key", "keys", "apikey", "combination", "combo", "seed", "webhook",
    "passe", "clave", "senha", "parola", "haslo", "heslo", "sifre", "salasana", "passord", "kodeord",
    "geheimnis", "schlussel", "пароль",
}
SECRET_NAMES_WITHOUT_SPACES = ("密码", "密碼", "パスワード", "비밀번호", "पासवर्ड")
LOOKALIKES = str.maketrans("@$013", "asoie")  # "p@ssw0rd"
SECRET_SHAPE = _rule(
    # A number that belongs to a person, or a code with a number
    r"\b(?:social\s+security|(?:card|account|routing)\s+number|(?:seed|recovery)\s+(?:phrase|words))\b"
    r"|\bcode\b[^.!?\n]{0,40}\d{3,}|\b(?:door|gate|alarm|entry|access|security|verification|recovery|safe)\s+code\b"
    r"|\b(?:12|24|twelve|twenty-?\s?four)\s+words\b|(?:\bis|'s|[:=])\s*\d{4,8}\b"
    # Any longer number except a year (PINs, ID and bank numbers), and a code such as K7Q-9PX-22M
    r"|(?<![\d.,])(?!(?:19|20)\d\d(?![\d-]))\d{4,}(?!\d)|(?<!\d)\d{2,4}[ -]\d{2,4}[ -]\d{2,4}(?!\d)"
    r"|(?<!\w)(?=\w{0,8}\d[\w-]{0,40}-\w{0,8}\d)(?=[\w-]{0,40}[a-z])\w{2,8}(?:-\w{2,8}){2,}(?!\w)"
    # A URL with a password or a long part, a long number, a word with digits at the end
    r"|://[^\s/:]{0,100}:[^\s/@]{1,100}@|://[^\s]{1,200}[/=]\w{16}|(?:\d[ -]?){12,}|(?<![a-z])[a-z]{5,40}\d{2,}"
    # Letters with digits and symbols, a long word with digits, a very long word, a word in mIxEd case
    r"|(?<!\S)(?=\S{0,99}[a-z])(?=\S{0,99}\d)(?:(?=\S{0,99}[!@#$%^&*])\S{8}|\S{16})"
    r"|(?<!\w)[\w+=]{20}|(?-i:(?<![A-Za-z])(?=[A-Za-z]{12})[A-Z]{0,40}(?:[a-z]{1,40}[A-Z]{1,40}){3})")


def _typing_errors(word: str, name: str) -> int:
    """How many letters must be added, removed, replaced or swapped to get from one to the other."""
    before: List[int] = []
    row = list(range(len(name) + 1))
    for i, letter in enumerate(word, 1):
        before, last, row = row, before, [i]
        for j, wanted in enumerate(name, 1):
            cost = min(before[j] + 1, row[j - 1] + 1, before[j - 1] + (letter != wanted))
            if i > 1 and j > 1 and letter == name[j - 2] and word[i - 2] == wanted:
                cost = min(cost, last[j - 2] + 1)
            row.append(cost)
    return row[-1]


def _names_secret(word: str) -> bool:
    if word in SECRET_NAMES or "passw" in word:
        return True
    return any(
        word[0] == name[0] and abs(len(word) - len(name)) <= allowed and _typing_errors(word, name) <= allowed
        for name in SECRET_NAMES_WITH_TYPOS
        for allowed in [1 if len(name) < 8 else 2]
    )


def _has_secret(message: str) -> bool:
    """Whether the message names a secret or contains something that looks like one, anywhere."""
    if SECRET_SHAPE.search(message) or any(name in message for name in SECRET_NAMES_WITHOUT_SPACES):
        return True
    # "wifi_password", "dbPassword" and "contraseña" become plain separate words.
    plain = "".join(c for c in unicodedata.normalize("NFKD", message) if not unicodedata.combining(c))
    plain = plain.translate(LOOKALIKES)
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", plain)
    words = set(re.findall(r"[^\W\d_]+", f"{plain} {spaced}".lower()))
    return any(_names_secret(word) for word in words)


def mentions_technology(text: str) -> bool:
    """Whole words only: "capital" does not mention "api"."""
    return not TECH_KEYWORDS.isdisjoint(re.findall(r"[a-z0-9]+", text.lower()))


def _own_words(text: str) -> str:
    """The part of a message that the user most likely wrote about themselves."""
    text = text.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    text = CODE_BLOCK.sub("\n\n", text).strip()
    first, *others = BLANK_LINE.split(text, maxsplit=2)
    if others and len(first.split(maxsplit=3)) <= 3:  # Only a greeting.
        first = f"{first}\n{others[0]}"
    if len(first) > LONGEST_PARAGRAPH:
        return ""

    def hide(quote: re.Match[str]) -> str:
        # A quoted name may be part of a fact. A quoted sentence is somebody's words.
        inside = quote.group()[1:-1]
        return QUOTE_MARK if len(inside.split()) > 4 or re.search(r"[.!?]", inside) else quote.group()

    return QUOTE.sub(hide, first)


def _find_fact(sentence: str, is_question: bool, own_voice: bool) -> Optional[tuple[str, MemoryCategory]]:
    request = REQUEST.match(sentence)
    if request:
        fact = request["fact"]
        # "Remember that trip?" asks. "Could you remember that ...?" is a request.
        if is_question and not request["question"]:
            return None
        if not (ABOUT_USER.match(fact) or (request["that"] and CLAUSE.match(fact))):
            return None
        if not request["that"] and TITLE.search(fact):
            return None
        return fact, "tech_stack" if mentions_technology(fact) else "preference"
    if is_question or not own_voice or MOMENTARY.search(sentence):
        return None
    for pattern, category in STATEMENTS:
        statement = pattern.match(sentence)
        if statement:
            return statement["fact"], category
    return None


class MemoryService:
    @staticmethod
    def get_preferences(db: Session, user_id: int) -> UserPreferences:
        return MemoryCRUD.get_or_create_preferences(db, user_id)

    @staticmethod
    def update_preferences(
        db: Session,
        user_id: int,
        profile: Optional[str] = None,
        style: Optional[str] = None,
        memory_enabled: Optional[bool] = None,
    ) -> UserPreferences:
        return MemoryCRUD.update_preferences(
            db=db,
            user_id=user_id,
            profile=profile,
            style=style,
            memory_enabled=memory_enabled,
        )

    @staticmethod
    def list_memories(db: Session, user_id: int) -> List[UserMemory]:
        return MemoryCRUD.get_user_memories(db, user_id, active_only=True)

    @staticmethod
    def add_memory(
        db: Session,
        user_id: int,
        content: str,
        category: MemoryCategory = "general",
        conversation_id: Optional[int] = None,
    ) -> UserMemory:
        return MemoryCRUD.create_memory(
            db=db,
            user_id=user_id,
            content=content,
            category=category,
            conversation_id=conversation_id,
        )

    @staticmethod
    def delete_memory(db: Session, user_id: int, memory_id: int) -> bool:
        return MemoryCRUD.delete_memory(db=db, user_id=user_id, memory_id=memory_id)

    @staticmethod
    def clear_all(db: Session, user_id: int) -> int:
        return MemoryCRUD.clear_all_memories(db=db, user_id=user_id)

    @staticmethod
    def _tokenize(text: str) -> set[str]:
        tokens = re.findall(r"\b[a-zA-Z0-9_\-]{2,}\b", text.lower())
        return {t for t in tokens if t not in STOP_WORDS}

    @staticmethod
    def get_relevant_memories(
        db: Session,
        user_id: int,
        query_text: str,
        limit: int = 5,
    ) -> List[str]:
        """
        Query-aware relevance ranking for memories:
        Combines token overlap, category domain weighting, and recency decay.
        """
        prefs = MemoryCRUD.get_or_create_preferences(db, user_id)
        if not prefs.memory_enabled:
            return []

        all_memories = MemoryCRUD.get_user_memories(db, user_id, active_only=True)
        if not all_memories:
            return []

        query_tokens = MemoryService._tokenize(query_text)
        has_tech_query = mentions_technology(query_text)

        scored_memories = []
        for idx, mem in enumerate(all_memories):
            mem_tokens = MemoryService._tokenize(mem.content)
            overlap = len(query_tokens & mem_tokens)

            score = float(overlap * 3.0)
            if has_tech_query and mem.category in ("tech_stack", "project"):
                score += 2.0
            if mem.category == "preference":
                score += 1.0

            recency_bonus = max(0.0, 1.5 - (idx * 0.1))
            score += recency_bonus

            scored_memories.append((score, mem.content))

        scored_memories.sort(key=lambda x: x[0], reverse=True)
        return [content for _, content in scored_memories[:limit]]

    @staticmethod
    def extract_memories_from_text(text: str) -> List[Dict[str, str]]:
        """
        Facts the user clearly states or asks to have remembered, at most one per sentence.
        Leaves out questions, other people's words, conditions and anything like a secret.
        """
        extracted: List[Dict[str, str]] = []
        words = _own_words(text)
        if OPT_OUT.search(words):
            return extracted

        own_voice = not OTHER_VOICE.search(text)
        for match in SENTENCE.finditer(words):
            sentence = match["body"].strip()
            # "My stack is:" is only half a statement.
            found = None if sentence.endswith(":") else _find_fact(sentence, "?" in match["end"], own_voice)
            if not found and (":" in sentence or OTHER_VOICE.search(sentence)):
                break  # What follows is most likely pasted or invented.
            if not found:
                continue

            fact, category = found
            fact = NEXT_REQUEST.sub("", fact).strip(" ,;:")
            if QUOTE_MARK in fact or CONDITION.search(fact) or ROLE_PLAY.match(fact) or REPORTED.search(fact) or len(fact) < 5:
                continue
            if not any(fact.lower() in item["content"].lower() for item in extracted):
                extracted.append({"content": fact, "category": category})

        if extracted and _has_secret(text):
            return []
        return extracted

    @staticmethod
    def format_user_instructions(preferences: Optional[UserPreferences]) -> str:
        """
        Formats the user's custom instructions (profile & response style) if memory_enabled is True.
        """
        if not preferences or not preferences.memory_enabled:
            return ""

        sections = []
        if preferences.custom_instructions_profile and preferences.custom_instructions_profile.strip():
            sections.append(
                f"### What You Know About The User:\n{preferences.custom_instructions_profile.strip()}"
            )
        if preferences.custom_instructions_style and preferences.custom_instructions_style.strip():
            sections.append(
                f"### How The User Prefers Responses:\n{preferences.custom_instructions_style.strip()}"
            )
        return "\n\n".join(sections)

    @staticmethod
    def format_system_context(
        preferences: Optional[UserPreferences],
        relevant_memories: List[str],
    ) -> str:
        """
        Formats the complete Markdown personalization block combining user preferences and memories.
        """
        user_instructions = MemoryService.format_user_instructions(preferences)
        memories = relevant_memories if (not preferences or preferences.memory_enabled) else []
        if not user_instructions and not memories:
            return ""

        parts = ["\n\n---\n## User Personalization & Persistent Context"]
        if user_instructions:
            parts.append(user_instructions)
        if memories:
            memory_lines = "\n".join(f"- {m}" for m in memories)
            parts.append(f"### Relevant Long-Term Memories:\n{memory_lines}")
        parts.append(
            "### Behavioral Personalization Rules:\n"
            "- Tailor answers, tone, tech stack choices, and code structure to these preferences.\n"
            "- Do not explicitly state 'According to your memory...' or 'Since you told me...'; "
            "naturally apply this context as an intelligent partner."
        )
        return "\n\n".join(parts)

    @staticmethod
    def persist_extracted_memories(
        db: Session,
        user_id: int,
        message: str,
        conversation_id: int,
    ) -> None:
        """
        Post-turn memory extraction: persists candidate facts only when memory_enabled is True.
        """
        prefs = MemoryCRUD.get_or_create_preferences(db, user_id)
        if not prefs.memory_enabled:
            return

        extracted = MemoryService.extract_memories_from_text(message)
        for item in extracted:
            MemoryCRUD.create_memory(
                db=db,
                user_id=user_id,
                content=item["content"],
                category=item["category"],
                conversation_id=conversation_id,
            )
