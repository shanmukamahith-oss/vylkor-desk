"""Short safety and conversation prompts and verified, reusable native Kore holding audio."""
import re
import wave
from functools import lru_cache
from pathlib import Path

LANGUAGES = {"HINGLISH": "hi", "HINDI": "hi", "TANGLISH": "ta", "TAMIL": "ta", "TELUGU": "te"}
SCRIPTS = {"ta": r"[\u0b80-\u0bff]|\b(?:irukku|aagala|venum|pannala|enna|kulir|illai|unga|enakku)\b",
           "hi": r"[\u0900-\u097f]|\b(?:mera|aap|nahi|nahin|thanda|kya|raha|dijiye)\b",
           "te": r"[\u0c00-\u0c7f]|\b(?:andi|garu|naaku|maaku|ledu|kaadu|kavali|cheyali)\b"}
HOLD = {"en": "Give me just a moment, I'll pull up your details.",
        "hi": "बस एक सेकंड दीजिए, मैं अभी आपकी डिटेल्स देख रही हूँ।",
        "ta": "ஒரு செகண்ட் இருங்க, உங்க டீட்டெயில்ஸ் பாத்துட்டு சொல்றேன்.",
        "te": "ఒక్క సెకండ్ అండి, మీ డీటెయిల్స్ చూసి చెప్తాను."}
PREFERENCE = {
    "en": "I'm sorry your {device} is giving you trouble. Would you like to try a couple of quick checks together, or would you prefer a technician to visit?",
    "hi": "समझ गई, {device} की वजह से आपको परेशानी हो रही है। हम दो छोटे चेक साथ में कर लें, या आप चाहेंगे कि टेक्नीशियन घर आए?",
    "ta": "உங்க {device}ல பிரச்சனைன்னு புரியுது. நாம ரெண்டு சின்ன செக் பண்ணிப் பாக்கலாமா, இல்ல டெக்னீஷியன் வீட்டுக்கு வரட்டுமா?",
    "te": "మీ {device}తో ఇబ్బంది పడుతున్నారని అర్థమైంది. మనం రెండు చిన్న చెక్స్ చేసి చూద్దామా, లేక టెక్నీషియన్ మీ ఇంటికి వస్తే బాగుంటుందా?",
}
HANDOFF = {
    "en": "I'm really sorry you're dealing with this. Would you like me to connect you with a technical specialist or a supervisor, or would you like to stay with me?",
    "hi": "आपको इतनी परेशानी हुई, इसके लिए माफ़ कीजिए। मैं किसी टेक्निकल स्पेशलिस्ट या सुपरवाइज़र से बात करवाऊँ, या आप मेरे साथ बात जारी रखना चाहेंगे?",
    "ta": "உங்களுக்கு இவ்வளவு சிரமம் ஆனதுக்கு மன்னிச்சுக்கோங்க. டெக்னிக்கல் ஸ்பெஷலிஸ்ட் கிட்ட பேசுறீங்களா, சூப்பர்வைசர் கிட்ட பேசுறீங்களா, இல்ல நம்ம தொடர்ந்து பேசலாமா?",
    "te": "మీకు ఇంత ఇబ్బంది కలిగినందుకు క్షమించండి. టెక్నికల్ స్పెషలిస్ట్‌తో మాట్లాడతారా, సూపర్‌వైజర్‌తో మాట్లాడతారా, లేక మనం ఇక్కడే మాట్లాడుకుందామా?",
}
CLOSING = {"en": "You're very welcome. Thank you for calling Vylkor Desk. Take care, goodbye!",
           "hi": "जी, कॉल करने के लिए शुक्रिया। अपना ख़याल रखिए, नमस्ते!",
           "ta": "சரிங்க, கால் பண்ணதுக்கு நன்றி. நல்லா இருங்க, வணக்கம்!",
           "te": "సరేనండి, కాల్ చేసినందుకు ధన్యవాదాలు. జాగ్రత్తగా ఉండండి, నమస్కారం!"}

def language(dialect: str, text: str, previous: str = "en") -> str:
    for key, pattern in SCRIPTS.items():
        if re.search(pattern, text, re.I):
            return key
    return LANGUAGES.get(dialect, previous)

@lru_cache(maxsize=4)
def holding_audio(lang: str) -> bytes:
    with wave.open(str(Path(__file__).with_name("call_audio") / (lang + ".wav")), "rb") as source:
        if source.getparams()[:3] != (1, 2, 24000):
            raise ValueError("Invalid native holding audio")
        return source.readframes(source.getnframes())

# Operational menu prompts quote no private case data and make no provider claims.
MENU: dict[str, dict[str, str]] = {
    "en": {"1": "Of course. Which appliance is giving you trouble?", "appliance": "What’s happening with your {device}?",
           "2": "I can arrange a visit. Which appliance needs attention, and what day and time work for you?",
           "4": "Which connected appliance would you like me to check?",
           "continue": "Of course, I’m here. What would you like help with next?",
           "forward": "You can tap the call button to speak with the {role} now. I’m here with you until you’re ready.",
           "callback": "A callback from the {role} has been requested. I can stay on the line with you.",
           "pending": "I’m checking the handoff details. Please stay with me."},
    "hi": {"1": "जी, किस अप्लायंस में दिक्कत आ रही है?", "appliance": "आपके {device} में क्या दिक्कत आ रही है?",
           "2": "जी, किस अप्लायंस के लिए टेक्नीशियन चाहिए? कौन सा दिन और टाइम ठीक रहेगा?",
           "4": "कौन सा कनेक्टेड अप्लायंस चेक करूँ?", "continue": "जी, मैं यहीं हूँ। बताइए, कैसे मदद करूँ?",
           "forward": "अभी कॉल बटन दबाकर आप {role} से बात कर सकते हैं। मैं यहीं हूँ।",
           "callback": "{role} से कॉलबैक की रिक्वेस्ट हो गई है। मैं लाइन पर हूँ।",
           "pending": "एक सेकंड दीजिए, मैं हैंडऑफ़ की डिटेल्स देख रही हूँ।"},
    "ta": {"1": "சரிங்க, எந்த மெஷின்ல பிரச்சனை?", "appliance": "உங்க {device}ல என்ன பிரச்சனைங்க?",
           "2": "எந்த மெஷினுக்கு டெக்னீஷியன் வேணும்? எந்த நாளும் நேரமும் உங்களுக்கு வசதியா இருக்கும்?",
           "4": "எந்த கனெக்டட் மெஷினை செக் பண்ணட்டும்?", "continue": "சரிங்க, நான் இங்கேயே இருக்கேன். வேற என்ன உதவி வேணும்?",
           "forward": "கால் பட்டனைத் தட்டினா இப்பவே {role} கிட்ட பேசலாம். நான் லைன்ல இருக்கேன்.",
           "callback": "{role} உங்களுக்கு கால் பண்ணச் சொல்லி கேட்டிருக்கோம். நான் லைன்ல இருக்கேன்.",
           "pending": "ஒரு செகண்ட் இருங்க, கால் மாத்துற டீட்டெயில்ஸ் பாக்கறேன்."},
    "te": {"1": "సరేనండి, ఏ పరికరంతో ఇబ్బంది వస్తోంది?", "appliance": "మీ {device}లో ఏం సమస్య వస్తోందండి?",
           "2": "ఏ పరికరం కోసం టెక్నీషియన్ కావాలండి? ఏ రోజు, ఏ టైమ్ మీకు కుదురుతుంది?",
           "4": "ఏ కనెక్టెడ్ పరికరాన్ని చెక్ చేయమంటారండి?", "continue": "సరేనండి, నేను లైన్‌లోనే ఉన్నాను. ఇంకేం సహాయం కావాలి?",
           "forward": "ఇప్పుడు కాల్ బటన్ నొక్కి {role}తో మాట్లాడొచ్చు. నేను లైన్‌లోనే ఉంటాను.",
           "callback": "{role} మీకు తిరిగి కాల్ చేయాలని రిక్వెస్ట్ చేశాము. నేను లైన్‌లోనే ఉంటాను.",
           "pending": "ఒక్క సెకండ్ అండి, కాల్ ట్రాన్స్‌ఫర్ వివరాలు చూస్తున్నాను."},
}
