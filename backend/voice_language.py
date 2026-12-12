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

# The six most common portal languages also have locally verified prompts, so a
# tool receipt, handoff, or cold opening never falls back to an English sentence.
LANGUAGES.update({"ENGLISH": "en", "KANNADA": "kn", "MALAYALAM": "ml", "MARATHI": "mr",
                  "BENGALI": "bn", "GUJARATI": "gu", "PUNJABI": "pa", "ODIA": "or", "ASSAMESE": "as"})
SCRIPT = {"en": r"[A-Za-z]", "hi": r"[\u0900-\u097f]", "mr": r"[\u0900-\u097f]",
          "ta": r"[\u0b80-\u0bff]", "te": r"[\u0c00-\u0c7f]", "kn": r"[\u0c80-\u0cff]",
          "ml": r"[\u0d00-\u0d7f]", "bn": r"[\u0980-\u09ff]", "as": r"[\u0980-\u09ff]",
          "gu": r"[\u0a80-\u0aff]", "pa": r"[\u0a00-\u0a7f]", "or": r"[\u0b00-\u0b7f]"}
MENU_READ = {
    "en": "One, appliance repair. Two, track a complaint. Three, book a technician. Four, smart diagnostics. Five, technical specialist. Six, supervisor. Seven, repeat the menu.",
    "hi": "एक, उपकरण की मरम्मत। दो, शिकायत की स्थिति। तीन, तकनीशियन बुलाएँ। चार, उपकरण की जाँच। पाँच, विशेषज्ञ से बात करें। छह, पर्यवेक्षक से बात करें। सात, विकल्प फिर सुनें।",
    "ta": "ஒன்று, சாதனப் பழுது. இரண்டு, புகாரின் நிலை. மூன்று, தொழில்நுட்ப வல்லுநர் வருகை. நான்கு, சாதனச் சோதனை. ஐந்து, நிபுணரிடம் பேச. ஆறு, மேற்பார்வையாளரிடம் பேச. ஏழு, மீண்டும் கேட்க.",
    "te": "ఒకటి, పరికరం మరమ్మత్తు. రెండు, ఫిర్యాదు స్థితి. మూడు, సాంకేతిక నిపుణుడి సందర్శన. నాలుగు, పరికరం పరీక్ష. ఐదు, నిపుణుడితో మాట్లాడండి. ఆరు, పర్యవేక్షకుడితో మాట్లాడండి. ఏడు, ఎంపికలు మళ్లీ వినండి.",
    "kn": "ಒಂದು, ಉಪಕರಣದ ದುರಸ್ತಿ. ಎರಡು, ದೂರಿನ ಸ್ಥಿತಿ. ಮೂರು, ತಂತ್ರಜ್ಞರ ಭೇಟಿ. ನಾಲ್ಕು, ಉಪಕರಣದ ಪರೀಕ್ಷೆ. ಐದು, ತಜ್ಞರ ಜೊತೆ ಮಾತು. ಆರು, ಮೇಲ್ವಿಚಾರಕರ ಜೊತೆ ಮಾತು. ಏಳು, ಆಯ್ಕೆಗಳನ್ನು ಮತ್ತೆ ಕೇಳಿ.",
    "ml": "ഒന്ന്, ഉപകരണത്തിന്റെ അറ്റകുറ്റപ്പണി. രണ്ട്, പരാതിയുടെ നില. മൂന്ന്, സാങ്കേതിക വിദഗ്ധന്റെ സന്ദർശനം. നാല്, ഉപകരണ പരിശോധന. അഞ്ച്, വിദഗ്ധനുമായി സംസാരിക്കുക. ആറ്, മേൽനോട്ട ഉദ്യോഗസ്ഥനുമായി സംസാരിക്കുക. ഏഴ്, വീണ്ടും കേൾക്കുക.",
    "mr": "एक, उपकरण दुरुस्ती. दोन, तक्रारीची स्थिती. तीन, तंत्रज्ञाची भेट. चार, उपकरणाची तपासणी. पाच, तज्ज्ञाशी बोला. सहा, पर्यवेक्षकाशी बोला. सात, पर्याय पुन्हा ऐका.",
    "bn": "এক, যন্ত্র মেরামত। দুই, অভিযোগের অবস্থা। তিন, কারিগরের পরিদর্শন। চার, যন্ত্র পরীক্ষা। পাঁচ, বিশেষজ্ঞের সঙ্গে কথা। ছয়, তত্ত্বাবধায়কের সঙ্গে কথা। সাত, আবার শুনুন।",
    "gu": "એક, ઉપકરણની મરામત. બે, ફરિયાદની સ્થિતિ. ત્રણ, ટેકનિશિયનની મુલાકાત. ચાર, ઉપકરણની તપાસ. પાંચ, નિષ્ણાત સાથે વાત. છ, નિરીક્ષક સાથે વાત. સાત, ફરી સાંભળો.",
    "pa": "ਇੱਕ, ਉਪਕਰਨ ਦੀ ਮੁਰੰਮਤ। ਦੋ, ਸ਼ਿਕਾਇਤ ਦੀ ਸਥਿਤੀ। ਤਿੰਨ, ਤਕਨੀਸ਼ੀਅਨ ਦੀ ਫੇਰੀ। ਚਾਰ, ਉਪਕਰਨ ਦੀ ਜਾਂਚ। ਪੰਜ, ਮਾਹਰ ਨਾਲ ਗੱਲ। ਛੇ, ਨਿਗਰਾਨ ਨਾਲ ਗੱਲ। ਸੱਤ, ਦੁਬਾਰਾ ਸੁਣੋ।",
    "or": "ଏକ, ଯନ୍ତ୍ର ମରାମତି। ଦୁଇ, ଅଭିଯୋଗର ସ୍ଥିତି। ତିନି, କାରିଗରଙ୍କ ଗସ୍ତ। ଚାରି, ଯନ୍ତ୍ର ପରୀକ୍ଷା। ପାଞ୍ଚ, ବିଶେଷଜ୍ଞଙ୍କ ସହ କଥା। ଛଅ, ପର୍ଯ୍ୟବେକ୍ଷକଙ୍କ ସହ କଥା। ସାତ, ପୁଣି ଶୁଣନ୍ତୁ।",
    "as": "এক, সঁজুলি মেৰামতি। দুই, অভিযোগৰ স্থিতি। তিনি, কাৰিকৰৰ ভ্ৰমণ। চাৰি, সঁজুলি পৰীক্ষা। পাঁচ, বিশেষজ্ঞৰ সৈতে কথা। ছয়, তত্ত্বাৱধায়কৰ সৈতে কথা। সাত, আকৌ শুনক।",
}
# hello, clarify, acknowledge verified detail, ask to confirm, waiting, goodbye
LINES = {
    "en": ("Hello", "How can I help?", "Here are the verified details.", "Is that correct?", "Just a moment, please.", "Thank you for calling."),
    "hi": ("नमस्ते", "बताइए, क्या दिक्कत हो रही है?", "आपकी पुष्टि की गई जानकारी यहाँ है।", "क्या ये जानकारी सही है?", "एक पल दीजिए।", "आपके फ़ोन के लिए धन्यवाद।"),
    "ta": ("வணக்கம்", "என்ன சிரமம் என்று சொல்லுங்க?", "உறுதிப்படுத்தப்பட்ட விவரங்கள் இதோ.", "இந்த விவரங்கள் சரிதானா?", "கொஞ்சம் பொறுங்க.", "அழைத்ததற்கு நன்றி."),
    "te": ("నమస్కారం", "ఏ సమస్య వస్తుందో చెబుతారా?", "నిర్ధారించిన వివరాలు ఇవిగో.", "ఈ వివరాలు సరైనవేనా?", "ఒక్క క్షణం ఆగండి.", "కాల్ చేసినందుకు ధన్యవాదాలు."),
    "kn": ("ನಮಸ್ಕಾರ", "ಏನು ತೊಂದರೆ ಆಗುತ್ತಿದೆ ಹೇಳುತ್ತೀರಾ?", "ಖಚಿತಪಡಿಸಿದ ವಿವರಗಳು ಇಲ್ಲಿವೆ.", "ಇವು ಸರಿಯಾಗಿವೆಯೇ?", "ಒಂದು ಕ್ಷಣ ಕಾಯಿರಿ.", "ಕರೆ ಮಾಡಿದ್ದಕ್ಕೆ ಧನ್ಯವಾದಗಳು."),
    "ml": ("നമസ്കാരം", "എന്താണ് പ്രശ്നമെന്ന് പറയാമോ?", "സ്ഥിരീകരിച്ച വിവരങ്ങൾ ഇവയാണ്.", "ഈ വിവരങ്ങൾ ശരിയാണോ?", "ഒരു നിമിഷം കാത്തിരിക്കാമോ?", "വിളിച്ചതിന് നന്ദി."),
    "mr": ("नमस्कार", "काय अडचण येत आहे?", "पडताळलेले तपशील हे आहेत.", "ही माहिती बरोबर आहे का?", "क्षणभर थांबा.", "फोन केल्याबद्दल धन्यवाद."),
    "bn": ("নমস্কার", "কী অসুবিধা হচ্ছে বলবেন?", "যাচাই করা তথ্য এখানে রয়েছে।", "এই তথ্য কি ঠিক?", "একটু অপেক্ষা করুন।", "ফোন করার জন্য ধন্যবাদ।"),
    "gu": ("નમસ્તે", "શું તકલીફ થઈ રહી છે?", "ચકાસેલી વિગતો અહીં છે.", "આ વિગતો સાચી છે?", "એક ક્ષણ રાહ જુઓ.", "ફોન કરવા બદલ આભાર."),
    "pa": ("ਸਤ ਸ੍ਰੀ ਅਕਾਲ", "ਕੀ ਮੁਸ਼ਕਲ ਆ ਰਹੀ ਹੈ?", "ਪੁਸ਼ਟੀ ਕੀਤੇ ਵੇਰਵੇ ਇਹ ਹਨ।", "ਕੀ ਇਹ ਵੇਰਵੇ ਸਹੀ ਹਨ?", "ਇੱਕ ਪਲ ਉਡੀਕ ਕਰੋ।", "ਫੋਨ ਕਰਨ ਲਈ ਧੰਨਵਾਦ।"),
    "or": ("ନମସ୍କାର", "କଣ ଅସୁବିଧା ହେଉଛି?", "ଯାଞ୍ଚ ହୋଇଥିବା ବିବରଣୀ ଏଠାରେ ଅଛି।", "ଏହି ବିବରଣୀ ଠିକ୍ ଅଛି କି?", "ଟିକେ ଅପେକ୍ଷା କରନ୍ତୁ।", "ଫୋନ୍ କରିଥିବାରୁ ଧନ୍ୟବାଦ।"),
    "as": ("নমস্কাৰ", "কি অসুবিধা হৈছে ক’বনে?", "পৰীক্ষা কৰা তথ্য ইয়াত আছে।", "এই তথ্য ঠিক আছেনে?", "অলপ অপেক্ষা কৰক।", "ফোন কৰাৰ বাবে ধন্যবাদ।"),
}
for code, line in LINES.items():
    HOLD.setdefault(code, line[4])
    CLOSING.setdefault(code, line[5])
    HANDOFF.setdefault(code, line[4])
    PREFERENCE.setdefault(code, line[1])
    row = MENU.setdefault(code, {})
    if "2" in row:
        row["3"] = row.pop("2")
    for key in ("1", "3", "4", "continue", "appliance"):
        row.setdefault(key, line[1])
    for key in ("forward", "callback", "pending"):
        row.setdefault(key, line[4])
    row["7"] = MENU_READ[code]


def language(dialect: str, text: str, previous: str | None = None) -> str:
    current = previous or LANGUAGES.get(dialect.upper(), "en")
    for name, code in LANGUAGES.items():
        if re.search(r"\b(?:speak|switch to|in|use|continue in)\s+" + name + r"\b", text, re.I):
            return code
    if current != "en" and re.search(SCRIPT[current], text):
        return current
    for code in ("kn", "ml", "gu", "pa", "or", "bn", "ta", "te", "hi"):
        if re.search(SCRIPTS.get(code, SCRIPT[code]), text, re.I):
            return code
    if len(re.findall(r"\b(?:please|would|could|you|the|with|can|what|want|is|need|my)\b", text, re.I)) >= 2:
        return "en"
    return current


def in_language(text: str, lang: str) -> bool:
    if lang == "en":
        return True
    if re.search(r"\b(?:I|you|your|our|the|with|can|shall|what|please|thanks|because|check|when|which|sorry|is|are)\b",
                 text, re.I):
        return False
    return bool(re.search(SCRIPT[lang], text)) and not re.search(
        r"\b(?:I (?:am|can|will|have)|you (?:can|have|are)|please (?:tell|check|confirm)|"
        r"your (?:booking|ticket|appointment)|would you|is there anything|let me|how can|what is)\b", text, re.I)


CHECK_IN = {"en": "Are you still there? Take your time. I'm here.",
            "hi": "क्या आप लाइन पर हैं? आराम से बताइए, मैं यहीं हूँ।",
            "te": "మీరు లైన్‌లో ఉన్నారా? తొందర లేదు, నేను ఇక్కడే ఉన్నాను.",
            "ta": "லைன்ல இருக்கீங்களா? அவசரமில்லை, நான் இங்கேயே இருக்கேன்.",
            "kn": "ನೀವು ಇನ್ನೂ ಇದ್ದೀರಾ? ಅವಸರವಿಲ್ಲ, ನಾನು ಇಲ್ಲೇ ಇದ್ದೇನೆ.",
            "ml": "ലൈനിലുണ്ടോ? ധൃതിയില്ല, ഞാൻ ഇവിടെത്തന്നെയുണ്ട്."}
CALLBACK_GREETING = {
    "hi": "आपके {appliance} की परेशानी के बारे में हमारी बात तय हुई थी। अब उसकी हालत कैसी है?",
    "ta": "உங்க {appliance} பிரச்சனை பற்றிப் பேச நேரம் குறிச்சிருந்தோம். இப்ப எப்படி இருக்கு?",
    "te": "మీ {appliance} సమస్య గురించి మాట్లాడటానికి మనం సమయం నిర్ణయించుకున్నాం. ఇప్పుడు ఎలా ఉంది?",
    "kn": "ನಿಮ್ಮ {appliance} ಸಮಸ್ಯೆ ಬಗ್ಗೆ ಮಾತನಾಡಲು ಸಮಯ ನಿಗದಿಮಾಡಿದ್ದೆವು. ಈಗ ಹೇಗಿದೆ?",
    "ml": "നിങ്ങളുടെ {appliance} പ്രശ്നത്തെക്കുറിച്ച് സംസാരിക്കാൻ സമയം നിശ്ചയിച്ചിരുന്നു. ഇപ്പോൾ എങ്ങനെയുണ്ട്?",
}
VISIT_SAVED = {"hi": "आपकी तकनीशियन की भेंट तय हो गई है।", "ta": "தொழில்நுட்ப வல்லுநரின் வருகை உறுதியாகிவிட்டது.",
               "te": "సాంకేతిక నిపుణుడి సందర్శన ఖరారైంది.", "kn": "ತಂತ್ರಜ್ಞರ ಭೇಟಿ ಖಚಿತವಾಗಿದೆ.",
               "ml": "സാങ്കേതിക വിദഗ്ധന്റെ സന്ദർശനം ഉറപ്പായി."}
LIVE_WAIT = {"hi": "मैं आपके साथ हूँ। अधिकारी के जुड़ने तक हम यहीं बात कर सकते हैं।",
             "ta": "நான் இங்கேயே இருக்கேன். அதிகாரி வரும் வரை நம்ம பேசலாம்.",
             "te": "నేను మీతోనే ఉన్నాను. అధికారి చేరే వరకు మనం మాట్లాడవచ్చు.",
             "kn": "ನಾನು ನಿಮ್ಮ ಜೊತೆಗಿದ್ದೇನೆ. ಅಧಿಕಾರಿ ಬರುವವರೆಗೂ ಮಾತನಾಡಬಹುದು.",
             "ml": "ഞാൻ കൂടെയുണ്ട്. ഉദ്യോഗസ്ഥൻ ചേരുന്നതുവരെ സംസാരിക്കാം."}
