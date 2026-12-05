import os
import re
import glob
import json
import time
from google import genai

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

# એક રનમાં કેટલા પ્રકરણ એકસાથે એડિટ કરવા (સુરક્ષિત લિમિટ: 3)
BATCH_CHAPTERS = 3

def find_std7_files():
    """ફક્ત Std7 ના MCQ અને Jodaka ની .js ફાઇલો જ શોધશે"""
    all_js = glob.glob("**/*.js", recursive=True)
    target_files = []
    for path in all_js:
        low = path.lower()
        if "std7" in low and ("mcq" in low or "jodaka" in low):
            target_files.append(path)
    return sorted(target_files)

def is_chapter_already_formatted(chunk_text, file_type):
    """ચેક કરે છે કે આ પ્રકરણ પહેલેથી નવા ફોર્મેટમાં છે કે નહીં"""
    # જો જૂની કીઝ (question, answer, optA વગેરે) હોય તો ફોર્મેટ કરવું જરૂરી છે
    old_keys = ['"question"', 'question:', '"answer"', 'answer:', 'optA', 'optionA', 'qa_list']
    if any(k in chunk_text for k in old_keys):
        return False

    if file_type == "MCQ":
        has_q = bool(re.search(r'\bq\s*:', chunk_text))
        has_opt = bool(re.search(r'\boptions\s*:\s*\[', chunk_text))
        has_num_ans = bool(re.search(r'\bans\s*:\s*[0-3]\b', chunk_text))
        return has_q and has_opt and has_num_ans
    else:  # JODAKA
        has_colA = bool(re.search(r'\bcolA\s*:\s*\[', chunk_text))
        has_colB = bool(re.search(r'\bcolB\s*:\s*\[', chunk_text))
        has_ans = bool(re.search(r'\bans\s*:\s*["\']\(1\)', chunk_text))
        return has_colA and has_colB and has_ans

def split_into_chapters(body_text):
    """ફાઇલના અંદરના ભાગને પ્રકરણ મુજબ ટુકડાઓમાં વહેંચે છે"""
    # પ્રકરણની કમેન્ટ (// --- પ્રકરણ...) મુજબ વિભાજન
    parts = re.split(r'(?=\n\s*//.*(?:પ્રકરણ|Chapter|chapter|\-\-\-))', body_text)
    if len(parts) <= 1:
        # જો કમેન્ટ ન હોય તો chapter: X મુજબ વિભાજન
        parts = re.split(r'(?=\{\s*chapter\s*:\s*\d+)', body_text)
    return [p for p in parts if p.strip()]

def convert_batch_with_ai(chunks_text, file_type):
    if file_type == "MCQ":
        format_rule = """
દરેક MCQ ને બરાબર નીચેના JavaScript Object ફોર્મેટમાં ફેરવો (એક પ્રશ્ન એક લાઇનમાં):
// --------- પ્રકરણ X: પ્રકરણનું નામ ---------
{ chapter: 1, q: "પ્રશ્ન અહીં...", options: ["વિકલ્પ 1", "વિકલ્પ 2", "વિકલ્પ 3", "વિકલ્પ 4"], ans: 2 },

મહત્વના નિયમો:
1. 'ans' માં હંમેશા સાચા વિકલ્પનો 0-based ઇન્ડેક્સ (0, 1, 2, અથવા 3) જ લખવો. (દા.ત. options માં પહેલો વિકલ્પ સાચો હોય તો ans: 0).
2. એક પણ પ્રશ્ન કે માહિતી ભૂંસાવી ન જોઈએ, બધો જ ડેટા જાળવી રાખવો.
3. ફક્ત JavaScript ઓબ્જેક્ટ્સ અને કમેન્ટ જ આપવા. ```javascript કે કોઈ વધારાનું લખાણ લખવું નહીં.
"""
    else:
        format_rule = """
દરેક જોડકાં (Jodaka) ને બરાબર નીચેના JavaScript Object ફોર્મેટમાં ફેરવો:
// --------- પ્રકરણ X: પ્રકરણનું નામ ---------
{
    chapter: 1, marks: 2,
    q: "યોગ્ય જોડકાં યોગ્ય રીતે જોડો:",
    colA: ["(1) પ્રથમ વિગત", "(2) બીજી વિગત"],
    colB: ["(a) વિકલ્પ a", "(b) વિકલ્પ b", "(c) વિકલ્પ c"],
    ans: "(1) - (b), (2) - (c)"
},

મહત્વના નિયમો:
1. colA માં "(1) ...", "(2) ..." અને colB માં "(a) ...", "(b) ...", "(c) ..." ફોર્મેટ રાખવું.
2. ans માં "(1) - (b), (2) - (c)" મુજબ સાચો જવાબ લખવો.
3. એક પણ જોડકું ભૂંસાવું ન જોઈએ, બધો જ ડેટા જાળવી રાખવો.
4. ફક્ત JavaScript ઓબ્જેક્ટ્સ અને કમેન્ટ જ આપવા. ```javascript કે કોઈ વધારાનું લખાણ લખવું નહીં.
"""

    prompt = f"""
તમે JavaScript ડેટા ફોર્મેટિંગ નિષ્ણાત છો. નીચે આપેલા ધોરણ 7 ના {file_type} ડેટાને નવા ફોર્મેટમાં રૂપાંતરિત કરો.
{format_rule}

મૂળ ડેટા:
{chunks_text}
"""
    models = ["gemini-2.5-flash", "gemini-2.0-flash"]
    for m in models:
        for attempt in range(1, 4):
            try:
                res = client.models.generate_content(model=m, contents=prompt)
                out = res.text.strip()
                # જો AI એ ભૂલથી ```javascript લખ્યું હોય તો સાફ કરવું
                out = re.sub(r'^```[a-zA-Z]*\n?', '', out)
                out = re.sub(r'\n?```$', '', out).strip()
                # સિન્ટેક્સ સુરક્ષા: { અને } સરખા હોવા જોઈએ
                if out and out.count("{") == out.count("}") and out.count("{") > 0:
                    if not out.endswith(","):
                        out += ","
                    return out
            except Exception as e:
                print(f"⚠️ પ્રયાસ {attempt}/3 નિષ્ફળ ({m}): {e}", flush=True)
                time.sleep(6)
    return None

def process_files():
    files = find_std7_files()
    if not files:
        print("Std7 ની કોઈ MCQ અથવા Jodaka ફાઇલ મળી નથી.", flush=True)
        return

    chapters_edited_in_this_run = 0

    for file_path in files:
        if chapters_edited_in_this_run >= BATCH_CHAPTERS:
            break

        file_type = "MCQ" if "mcq" in file_path.lower() else "JODAKA"
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

        # ફાઇલનું હેડર (var xyz = [) અને અંત (];) અલગ તારવવું જેથી માળખું ન તૂટે
        first_bracket = content.find("[")
        last_bracket = content.rfind("]")
        if first_bracket == -1 or last_bracket == -1:
            print(f"Skipping {file_path}: Array brackets [ ] not found.", flush=True)
            continue

        header = content[:first_bracket + 1]
        body = content[first_bracket + 1:last_bracket]
        footer = content[last_bracket:]

        chunks = split_into_chapters(body)
        modified = False

        for i, chunk in enumerate(chunks):
            if chapters_edited_in_this_run >= BATCH_CHAPTERS:
                break

            if is_chapter_already_formatted(chunk, file_type):
                continue

            print(f"🔄 એડિટ થઈ રહ્યું છે: {file_path} (ભાગ {i+1}/{len(chunks)})...", flush=True)
            converted = convert_batch_with_ai(chunk, file_type)
            if converted:
                chunks[i] = "\n    " + converted
                modified = True
                chapters_edited_in_this_run += 1
                print(f"✅ ભાગ {i+1} સફળતાપૂર્વક નવા ફોર્મેટમાં ફેરવાઈ ગયો!", flush=True)
                time.sleep(3)  # API Rate limit બચાવવા માટે
            else:
                print(f"❌ ભાગ {i+1} માં એરર આવી, મૂળ ડેટા સુરક્ષિત રાખ્યો છે.", flush=True)

        if modified:
            new_body = "\n".join(chunks)
            # છેલ્લા આઇટમ પછીનો વધારાનો કોમા સાફ કરવો
            new_body = re.sub(r',\s*$', '\n', new_body)
            updated_file = f"{header}\n{new_body}{footer}"
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(updated_file)
            print(f"💾 ફાઇલ સેવ થઈ ગઈ: {file_path}", flush=True)

    if chapters_edited_in_this_run == 0:
        print("🎉 ધોરણ 7 ના તમામ MCQ અને Jodaka પહેલેથી જ નવા ફોર્મેટમાં તૈયાર છે!", flush=True)

if __name__ == "__main__":
    process_files()
      
