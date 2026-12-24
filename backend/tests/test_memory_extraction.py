"""Which sentences become a stored fact about the user, and which do not."""
import pytest

from app.db.session import SessionLocal
from app.services.memory import MemoryService

SAVED = [
    # Requests to remember something
    ("Remember that I prefer metric units.", "I prefer metric units", "preference"),
    ("Please remember that my sister's name is Ingrid.", "my sister's name is Ingrid", "preference"),
    ("Please remember my working hours are 9 to 3.", "my working hours are 9 to 3", "preference"),
    ("please remember i'm vegetarian", "i'm vegetarian", "preference"),
    ("Could you remember that I prefer metric units?", "I prefer metric units", "preference"),
    ("Can you please remember that we deploy on Thursdays?", "we deploy on Thursdays", "preference"),
    ("Can you remember that I live in Oslo", "I live in Oslo", "preference"),
    ("Would you remember that the office is closed on Mondays?", "the office is closed on Mondays", "preference"),
    ("I'd like you to remember that I have two cats.", "I have two cats", "preference"),
    ("Keep in mind that I only have an hour a day.", "I only have an hour a day", "preference"),
    ("Please keep in mind that English is not my first language.", "English is not my first language", "preference"),
    ("Don't forget that my exam is on 4 June.", "my exam is on 4 June", "preference"),
    ("Please don’t forget that I’m left-handed.", "I'm left-handed", "preference"),
    ("Do not forget that our budget is 500 euros.", "our budget is 500 euros", "preference"),
    ("Note that I use a screen reader.", "I use a screen reader", "preference"),
    ("Remember: I don't eat pork.", "I don't eat pork", "preference"),
    ("Hi! Please remember that I use Python 3.14 at work.", "I use Python 3.14 at work", "tech_stack"),
    ("Remember that our backend runs on Node.js and Postgres.", "our backend runs on Node.js and Postgres", "tech_stack"),
    ("Thanks. Also, remember that our APIs return JSON.", "our APIs return JSON", "tech_stack"),
    ("Remember that my main branch is called \"trunk\".", 'my main branch is called "trunk"', "preference"),
    ("Please remember that I use Rust and tell me about lifetimes.", "I use Rust", "preference"),
    ("Remember that I prefer short answers. What is a monad?", "I prefer short answers", "preference"),
    ("Hello!\n\nPlease remember that I am training for a marathon.", "I am training for a marathon", "preference"),
    ("Remember that I love capital cities.", "I love capital cities", "preference"),
    ("Please remember this: my son is called Emil.", "my son is called Emil", "preference"),
    ("Hey, could you please keep in mind that I'm colour blind?", "I'm colour blind", "preference"),
    ("Kindly remember that we write dates as day, month, year.", "we write dates as day, month, year", "preference"),
    ("Remember that Anna is our project lead.", "Anna is our project lead", "preference"),
    ("Bear in mind that my laptop has 8 GB of memory.", "my laptop has 8 GB of memory", "preference"),
    ("Remember our database is read-only on weekends!", "our database is read-only on weekends", "tech_stack"),
    ("Don't forget I don't drink coffee, thanks", "I don't drink coffee", "preference"),
    ("Please remember that you should answer me in Danish.", "you should answer me in Danish", "preference"),
    # The way people type
    ("can u remember that my flight is on Sunday?", "my flight is on Sunday", "preference"),
    ("Pls remember that I dont drink milk", "I dont drink milk", "preference"),
    ("plz remember im deaf in one ear", "im deaf in one ear", "preference"),
    ("ok cool, pls keep in mind im new to this", "im new to this", "preference"),
    ("dont forget that i work nights", "i work nights", "preference"),
    ("Please remeber that I live in Turin.", "I live in Turin", "preference"),
    ("Remember this: my shop opens at noon.", "my shop opens at noon", "preference"),
    ("Remember that my brother plays the cello.", "my brother plays the cello", "preference"),
    ("Please remember that the gym closes on Sundays.", "the gym closes on Sundays", "preference"),
    ("Remember that dinner is at seven in our house.", "dinner is at seven in our house", "preference"),
    # Plain statements
    ("I prefer tabs over spaces.", "I prefer tabs over spaces", "preference"),
    ("By the way, I prefer answers without emojis.", "I prefer answers without emojis", "preference"),
    ("My stack is Django and Vue.", "My stack is Django and Vue", "tech_stack"),
    ("my tech stack is mostly python and react", "my tech stack is mostly python and react", "tech_stack"),
    ("I am a data scientist at a small hospital.", "I am a data scientist at a small hospital", "tech_stack"),
    ("Hi, I am a high school teacher. Can you help me plan a lesson?", "I am a high school teacher", "tech_stack"),
    ("I work as a translator.", "I work as a translator", "tech_stack"),
    ("My project is called Blue Heron.", "My project is called Blue Heron", "project"),
    ("My project name is Tidepool.", "My project name is Tidepool", "project"),
    ("I am building a recipe app for my family.", "I am building a recipe app for my family", "project"),
    ("I really prefer working examples to long explanations.",
     "I really prefer working examples to long explanations", "preference"),
    ("I usually prefer trains to planes.", "I usually prefer trains to planes", "preference"),
    ("My stack is Elixir with Phoenix.", "My stack is Elixir with Phoenix", "tech_stack"),
    ("I am a freelance photographer and I travel a lot.", "I am a freelance photographer and I travel a lot", "tech_stack"),
    ("I am a complete beginner.", "I am a complete beginner", "tech_stack"),
    ("My project is a weather station for schools.", "My project is a weather station for schools", "project"),
    ("I'm building my own bookshelf from oak.", "I'm building my own bookshelf from oak", "project"),
    ("I build mobile apps for clients.", "I build mobile apps for clients", "project"),
]

NOT_SAVED = [
    # Questions, also about the past
    "Can you remember what I said about my boss?",
    "Do you remember the capital of France?",
    "Do you remember that I prefer tea?",
    "Can you remember my name?",
    "Can you remember that restaurant I mentioned?",
    "Could you remember if we talked about this?",
    "Remember that trip we planned?",
    "Remember that time we fixed the printer.",
    "Remember I told you about my interview?",
    "How do I remember that a noun is feminine?",
    "What should I keep in mind that beginners forget?",
    "Am I right that I am a teacher in the eyes of the law?",
    "I am a developer, right?",
    # Reported speech, quotes, pasted text, code
    "She told me to remember that the door sticks.",
    "My coach always says remember that rest is training.",
    "He said \"please remember that I prefer window seats\" and left.",
    "“Remember that I am a king. I prefer gold,” he shouted.",
    "> Remember that I prefer tea.\nWhat does this reply mean?",
    "Why does this fail?\n```python\n# Remember that I prefer spaces\n# My stack is Python\n```",
    "Summarise this email:\nHi team,\nPlease remember that our office moves in May. I prefer Tuesdays.",
    "Translate this into French. I am a nurse and I prefer night shifts.",
    "What do you think of this letter?\n\nI am a teacher with ten years of experience.\nI prefer small classes.",
    "Dear Ms Holm, thank you for your time. I am a designer from Malmo.",
    # Negations
    "Don't remember this: I am a nurse.",
    "Please do not remember that I like jazz.",
    "Remember that I like jazz. Actually, don't save that.",
    "You don't need to remember that I was late.",
    # Titles
    "Remember the Titans is a good film.",
    "Who sang Remember My Name?",
    "Remember Me is my favourite Pixar song.",
    # Conditions and invented situations
    "If I ask twice, remember that I am in a hurry.",
    "Remember that I want tea if it rains.",
    "Imagine I am a pirate.",
    "Act as my interviewer. I am a developer with no experience.",
    # Statements that are not lasting facts
    "I am a bit tired.",
    "I'm a little lost here.",
    "I am a huge mess today.",
    "I am building up to a question.",
    "I'm building on what you said.",
    "I prefer not to say.",
    "I prefer the second one.",
    "I prefer that.",
    "My stack is broken again.",
    "My stack is overflowing in this recursive function.",
    "My project is late.",
    "My project is a disaster.",
    "I'm building a Docker image and it fails.",
    "Remember that my stack is:\nSee the attached list.",
    # Somebody else's voice
    "I'm a nurse and you are the patient. Start.",
    "I'm a teacher, that is what my sister answers when people ask.",
    "I am a baker from Ghent. How do I say this in Dutch?",
    "I am a careful engineer with broad experience. Improve this summary.",
    "I am a doctor. Does this sound natural?",
    "Remember that you are a grumpy wizard.",
    "I am a painter, wrote the old man in the diary.",
    # Things that must never be stored
    "Remember that my password is hunter2.",
    "Please remember my wifi password: maple-tree-42",
    "Remember that my API key is abc123.",
    "Remember that the door code is 4821.",
    "Remember that Tr0ub4dor&3 is what I type at work.",
    "My bank card PIN. Remember that it is 4821.",
    "Remember that my card number is 4000 1234 5678 9010.",
    "Remember that I use " + "sk-" + "a1B2" * 10 + " for billing.",
]

# Each is preceded or followed by a request that would be saved without the secret.
SECRETS = [
    "my pasword is plumtree", "my passwrd is plumtree", "the passowrd is plumtree", "my pass is plumtree",
    "my pw is plumtree", "wifi_password is plumtree", "DB_PASSWORD=plumtree", "dbPassword is plumtree",
    "mypassword is plumtree", "the OTP is 1234", "my PIN is 1234", "client_secret is plumtree",
    "mein Passwort ist plumtree", "mon mot de passe est plumtree", "mi contraseña es plumtree",
    "minha senha é plumtree", "mijn wachtwoord is plumtree", "mitt lösenord är plumtree",
    "мой пароль plumtree", "我的密码是 plumtree", "내 비밀번호는 plumtree", "the credentails are plumtree", "the code for the shed is 1234",
    "the locker combination is 12 34 56", "I use plumtree77 everywhere",
    "my suitcase is 7391", "my tablet's 739104", "the pa$$word is plumtree", "my s3cret is plumtree",
    "my wallet seed is plum pear fig", "my 24 words are plum pear fig",
    "I post to https://chat.example.com/in/plumpearfigapplequince",
    "I use kQwRtYpLmNbVcXzAs everywhere", "I use abcdefghijklmnopqrstuvwxyz everywhere",
]


@pytest.mark.parametrize("secret", SECRETS)
def test_nothing_is_saved_from_a_message_with_a_secret(secret):
    for text in (f"Remember that {secret}.", f"Remember that I like plums. {secret}.",
                 f"{secret}. Remember that I like plums.", f"I prefer plums.\n\nSome other text.\n\n{secret}"):
        assert MemoryService.extract_memories_from_text(text) == []


@pytest.mark.parametrize("text, content, category", SAVED)
def test_clear_statement_or_request_is_saved(text, content, category):
    assert MemoryService.extract_memories_from_text(text) == [{"content": content, "category": category}]


@pytest.mark.parametrize("text", NOT_SAVED)
def test_anything_else_is_not_saved(text):
    assert MemoryService.extract_memories_from_text(text) == []


def test_several_facts_in_one_message_are_saved_once_each():
    text = "I prefer dark mode. My stack is Python. Remember that I prefer dark mode."
    contents = [item["content"] for item in MemoryService.extract_memories_from_text(text)]
    assert contents == ["I prefer dark mode", "My stack is Python"]


def test_long_messages_are_read_quickly():
    for text in ("remember that " * 20_000, "\"" * 50_000, "hi " * 50_000, "I am a " + "very " * 50_000, "my " * 50_000,
                 "I prefer plums.\n\n" + "passage " * 50_000 + "password",
                 "I prefer plums. " + "aA" + "A" * 200_000, "I prefer plums. a" + "a" * 200_000):
        assert MemoryService.extract_memories_from_text(text) == []


@pytest.mark.parametrize("query, tech_first", [
    ("Is the capital of Norway expensive?", False),
    ("Which APIs do we expose?", True),
    ("Is this react-based?", True),
])
def test_ranking_matches_technology_as_whole_words(client, query, tech_first):
    res = client.post("/auth/register", json={
        "name": "Rank", "email": "rank@example.com", "password": "password123"})
    user_id = res.json()["user"]["id"]
    with SessionLocal() as db:
        MemoryService.add_memory(db, user_id, "Uses Django", category="tech_stack")
        MemoryService.add_memory(db, user_id, "Likes long walks", category="preference")
        ranked = MemoryService.get_relevant_memories(db, user_id, query)
    assert (ranked[0] == "Uses Django") is tech_first


@pytest.mark.parametrize("text", [
    "Remember that my social is 512-84-7739",
    "Remember that my sort code is 20-45-19",
    "Remember that my safe is 14-32-07",
    "Remember that my phone unlocks with 2580",
    "Remember that my access is K7Q-9PX-22M",
    "Remember that my member number is 48 21 77 03",
])
def test_messages_with_long_numbers_or_codes_are_never_saved(text):
    assert MemoryService.extract_memories_from_text(text) == []


@pytest.mark.parametrize("text", [
    "Remember that my company was founded in 2019",
    "Remember that my team has 12 people",
    "Remember that my son is a 10-year-old",
])
def test_years_and_small_numbers_do_not_prevent_saving(text):
    assert MemoryService.extract_memories_from_text(text)
