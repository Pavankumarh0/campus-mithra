"""Small talk, so the kiosk feels like a conversation: "hi, how are you?",
"who are you?", "thank you", "bye". Answered at once, without the campus
search or the language model, and never mistaken for a campus question.

reply(text) -> the answer, or None when the text is a real question. A
greeting that also asks something ("hi, where is the library?") is a real
question: only the question is answered.
"""
import random
import re

_W = r"[\s,.!?]*"
_NAME = r"(?:mithra|campus mithra|robot|buddy|friend|bro|sir|madam|there)?"

_GREETING = r"(?:hi+|hello+|hey+|hii+|namaste|namaskara|namaskar|good (?:morning|afternoon|evening)|yo)"
_HOW = r"(?:how (?:are|r) (?:you|u)(?: doing)?(?: today)?|how(?:'s| is) it going|what'?s up|wassup|sup|how do you do)"
_WHO = r"(?:who are (?:you|u)|what(?:'s| is) your name|your name|introduce yourself|tell me about yourself|are you (?:a )?(?:robot|human|ai))"
_CAN = r"(?:what can (?:you|u) do|how can (?:you|u) help(?: me)?|what do (?:you|u) do|help me|what should i ask)"
_THANKS = r"(?:thanks?(?: you)?(?: so much| very much| a lot)?|thank u|thx|dhanyavaad|dhanyavadagalu|shukriya)"
_BYE = r"(?:bye+|good ?bye|see (?:you|u)(?: later)?|ok bye|that'?s all|nothing else|i'?m done)"
_FINE = r"(?:(?:i'?m|i am) (?:fine|good|great|ok(?:ay)?|doing (?:good|well|great))|(?:fine|good|great|ok(?:ay)?|cool|nice|awesome|super)(?: thanks?(?: you)?)?|me too)"

_ONLY = lambda body: re.compile(rf"^{_W}{body}{_W}{_NAME}{_W}$", re.I)

GREET_HOW = re.compile(rf"^{_W}(?:{_GREETING}{_W}{_NAME}{_W})?{_HOW}{_W}{_NAME}{_W}$", re.I)
GREET = _ONLY(_GREETING)
WHO = re.compile(rf"^{_W}(?:{_GREETING}{_W}{_NAME}{_W})?{_WHO}{_W}{_NAME}{_W}$", re.I)
CAN = re.compile(rf"^{_W}(?:{_GREETING}{_W}{_NAME}{_W})?{_CAN}{_W}{_NAME}{_W}$", re.I)
THANKS = _ONLY(rf"(?:{_THANKS}|ok(?:ay)?{_W}{_THANKS}|{_THANKS}{_W}(?:mithra)?{_W}(?:bye)?)")
BYE = _ONLY(rf"(?:{_THANKS}{_W})?{_BYE}")
FINE = _ONLY(rf"(?:{_FINE})(?:{_W}(?:and|what about) (?:you|u))?")

ANSWERS = {
    "how": [
        "I'm doing great, thank you for asking! I'm Campus Mithra. How can I help you today? You can ask me about admissions, fees, departments or where any building is.",
        "I'm very well, thanks! It's a lovely day at BIET. What would you like to know about the campus?",
    ],
    "greet": [
        "Namaste! I'm Campus Mithra, your guide to BIET Davanagere. How can I help you today?",
        "Hello! Nice to meet you. Ask me anything about BIET: admissions, fees, hostels, events, or where a building is.",
    ],
    "who": [
        "I'm Campus Mithra, the help kiosk of Bapuji Institute of Engineering and Technology, Davanagere. I can tell you about admissions, fees, departments, events and show you the way around campus.",
    ],
    "can": [
        "I can answer questions about BIET admissions, fees, cutoffs, hostels, placements and departments, tell you today's events, and give you a map to any building. You can also tell me what you need to get done, and I'll make you a step-by-step plan.",
    ],
    "thanks": [
        "You're welcome! Is there anything else I can help you with?",
        "Happy to help! Ask me anything else about the campus.",
    ],
    "bye": [
        "Goodbye! Have a wonderful day at BIET.",
        "Bye! Come back any time you need help.",
    ],
    "fine": [
        "Glad to hear that! What can I help you with today?",
        "That's great! What would you like to know about BIET?",
    ],
}


def kind(text: str) -> str | None:
    t = (text or "").strip()
    if not t or len(t) > 80:
        return None
    for name, rx in (("how", GREET_HOW), ("who", WHO), ("can", CAN), ("bye", BYE), ("thanks", THANKS), ("fine", FINE), ("greet", GREET)):
        if rx.match(t):
            return name
    return None


def reply(text: str) -> str | None:
    k = kind(text)
    return random.choice(ANSWERS[k]) if k else None
