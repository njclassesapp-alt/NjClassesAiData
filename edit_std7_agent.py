import os
import re
import glob
import json
import time
from google import genai

client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

# એક રનમાં કેટલા પ્રકરણ એડિટ કરવા (સુરક્ષિત લિમિટ: 3)
BATCH_CHAPTERS = 3
PENDING_FILE = "system/std7_pending.json"

def find_std7_target_files():
    """ફક્ત Std7 ફોલ્ડરમાંથી *_MCQs.js અને *_MatchPairs.js ફાઇલો જ શોધશે"""
    all_js = glob.glob("Std7/**/*.js", recursive=True)
    target_files = []
    for path in all_js:
        fname = os.path.basename(path).lower()
        if "mcq" in fname or "matchpairs" in fname or "jodaka" in fname:
            target_files.append(path)
    return sorted(target_files)

def is_chapter_already_formatted(chunk_text, file_type):
    """ચેક કરે છે કે આ પ્રકરણ પહેલેથી નવા ફોર્મેટમાં છે કે નહીં"""
    old_keys = ['"question"', 'question:', '"answer"', 'answer:', 'optA', 'optionA', 'qa_list', '"chapterName"']
    if any(k in chunk_text for k in old_keys):
        return False

    if file_type == "MCQ":
        has_q = bool(re.search(r'\bq\s*:', chunk_text))
        has_opt = bool(re.search(r'\boptions\s*:\s*\[', chunk_text))
        has_num_ans = bool(re.search(r'\bans\s*:\s*[0-3]\b', chunk_text))
        return has_q and has_opt and has_num_ans
    else:  # MATCHPAIRS
        has_colA = bool(re.search(r'\bcolA\s*:\s*\[', chunk_text))
        has_colB = bool(re.search(r'\bcolB\s*:\s*\[', chunk_text))
        has_ans = bool(re.search(r'\bans\s*:\s*["\']\(1\)', chunk_text))
        return has_colA and has_colB and has_ans

def extract_var_name(content, file_path):
    """ફાઇલની પહેલી લાઇનમાંથી var નું નામ જાળવી રાખે છે"""
    m = re.search(r'(?:var|const|let)\s+([a-zA-Z0-9_]+)\s*=', content)
    if m:
        return m.group(1)
    return os.path.splitext(os.path.basename(file_path))[0]

def split_raw_file_into_chapters(content):
    """ફાઇલ { "1": ... } હોય કે [ ... ] હોય, તેને પ્રકરણ મુજબ ટુકડાઓમાં વહેંચે છે"""
    # ૧. જો ફાઇલ { "1": { ... }, "2": { ... } } Object ફોર્મેટમાં હોય
    first_brace = content.find("{")
    first_bracket = content.find("[")
    if first_brace != -1 and (first_bracket == -1 or first_brace < first_bracket):
        body = content[first_brace + 1:]
        if body.rstrip().endswith("};"):
            body = body.rstrip()[:-2]
        elif body.rstrip().endswith("}"):
            body = body.rstrip()[:-1]
        parts = re.split(r'(?=\n?\s*["\']?\d+["\']?\s*:\s*\{)', body)
        return [p.strip().rstrip(",") for p in parts if p.strip()]

    # ૨. જો ફાઇલ [ ... ] Array ફોર્મેટમાં હોય
    if first_bracket != -1:
        last_bracket = content.rfind("]")
        body = content[first_bracket + 1 : last_bracket] if last_bracket != -1 else content[first_bracket + 1 :]
        parts = re.split(r'(?=\n\s*//.*(?:પ્રકરણ|Chapter|chapter|\-\-\-))', body)
        if len(parts) <= 1:
            parts = re.split(r'(?=\{\s*chapter\s*:\s*\d+)', body)
        return [p.strip() for p in parts if p.strip()]

    return [content.strip()]

def convert_chapter_with_ai(chunk_text, file_type):
    if file_type == "MCQ":
        format_rule = """
દરેક MCQ ને બરાબર નીચેના JavaScript Object ફોર્મેટમાં ફેરવો (દરેક પ્રશ્ન એક જ લાઇનમાં):
// --------- પ્રકરણ X: પ્રકરણનું નામ ---------
{ chapter: 1, q: "પ્રશ્ન અહીં...", options: ["વિકલ્પ 1", "વિકલ્પ 2", "વિકલ્પ 3", "વિકલ્પ 4"], ans: 2 },

કડક નિયમો:
1. 'ans' માં હંમેશા સાચા વિકલ્પનો 0-based ઇન્ડેક્સ (0, 1, 2, અથવા 3) જ લખવો. (દા.ત. options માં પહેલો વિકલ્પ સાચો હોય તો ans: 0, ત્રીજો હોય તો ans: 2).
2. 'chapter' માં પ્રકરણનો સાચો નંબર (1, 2, 3...) લખવો.
3. એક પણ પ્રશ્ન કે વિકલ્પ ભૂંસાવો ન જોઈએ, બધો જ મૂળ ડેટા જાળવી રાખવો.
4. ફક્ત JavaScript ઓબ્જેક્ટ્સ અને કમેન્ટ જ આપવા. ```javascript કે કોઈ વધારાનું લખાણ લખવું નહીં.
"""
    else:
        format_rule = """
દરેક જોડકાં (MatchPairs) ને બરાબર નીચેના JavaScript Object ફોર્મેટમાં ફેરવો:
// --------- પ્રકરણ X: પ્રકરણનું નામ ---------
{
    chapter: 1, marks: 2,
    q: "યોગ્ય જોડકાં યોગ્ય રીતે જોડો:",
    colA: ["(1) પ્રથમ વિગત", "(2) બીજી વિગત"],
    colB: ["(a) વિકલ્પ a", "(b) વિકલ્પ b", "(c) વિકલ્પ c"],
    ans: "(1) - (b), (2) - (c)"
},

કડક નિયમો:
1. colA માં "(1) ...", "(2) ..." અને colB માં "(a) ...", "(b) ...", "(c) ..." ફોર્મેટ રાખવું.
2. ans માં "(1) - (b), (2) - (c)" મુજબ સાચો જવાબ લખવો.
3. એક પણ જોડકું ભૂંસાવું ન જોઈએ, બધો જ મૂળ ડેટા જાળવી રાખવો.
4. ફક્ત JavaScript ઓબ્જેક્ટ્સ અને કમેન્ટ જ આપવા. ```javascript કે કોઈ વધારાનું લખાણ લખવું નહીં.
"""

    prompt = f"""
તમે JavaScript ડેટા ફોર્મેટિંગ નિષ્ણાત છો. નીચે આપેલા ધોરણ 7 ના {file_type} ડેટાને નવા ફોર્મેટમાં રૂપાંતરિત કરો.
{format_rule}

મૂળ ડેટા:
{chunk_text}
"""
    models = ["gemini-2.5-flash", "gemini-2.0-flash"]
    for m in models:
        for attempt in range(1, 4):
            try:
                res = client.models.generate_content(model=m, contents=prompt)
                out = res.text.strip()
                out = re.sub(r'^```[a-zA-Z]*\n?', '', out)
                out = re.sub(r'\n?```$', '', out).strip()
                if out and out.count("{") == out.count("}") and out.count("{") > 0:
                    if not out.endswith(","):
                        out += ","
                    return out
            except Exception as e:
                print(f"⚠️ પ્રયાસ {attempt}/3 નિષ્ફળ ({m}): {e}", flush=True)
                time.sleep(6)
    return None

def load_pending():
    if os.path.exists(PENDING_FILE):
        with open(PENDING_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_pending(data):
    os.makedirs(os.path.dirname(PENDING_FILE), exist_ok=True)
    with open(PENDING_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def write_formatted_js(file_path, var_name, formatted_chunks):
    body = "\n\n".join(formatted_chunks)
    body = re.sub(r',\s*$', '', body)
    final_code = f"var {var_name} = [\n{body}\n];\n"
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(final_code)

def process_files():
    files = find_std7_target_files()
    if not files:
        print("Std7 ફોલ્ડરમાં કોઈ MCQs અથવા MatchPairs ફાઇલ મળી નથી.", flush=True)
        return

    pending_state = load_pending()
    edited_count = 0

    for file_path in files:
        if edited_count >= BATCH_CHAPTERS:
            break

        file_type = "MCQ" if "mcq" in os.path.basename(file_path).lower() else "MATCHPAIRS"

        # જો આ ફાઇલનું અધૂરું કામ પહેલેથી pending માં હોય તો ત્યાંથી આગળ વધવું
        if file_path in pending_state:
            state = pending_state[file_path]
            var_name = state["var_name"]
            done_chunks = state["done_chunks"]
            remaining_chunks = state["remaining_chunks"]
        else:
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()
            var_name = extract_var_name(content, file_path)
            all_chunks = split_raw_file_into_chapters(content)
            done_chunks = []
            remaining_chunks = []
            for ch in all_chunks:
                if is_chapter_already_formatted(ch, file_type):
                    ch_clean = ch if ch.endswith(",") else ch + ","
                    done_chunks.append(ch_clean)
                else:
                    remaining_chunks.append(ch)

            if not remaining_chunks:
                continue

        print(f"📂 ફાઇલ: {file_path} | બાકી પ્રકરણો: {len(remaining_chunks)}", flush=True)
        file_changed = False

        while remaining_chunks and edited_count < BATCH_CHAPTERS:
            current_chunk = remaining_chunks[0]
            print(f"🔄 એડિટ થઈ રહ્યું છે ({file_path}) - બાકી: {len(remaining_chunks)}...", flush=True)
            converted = convert_chapter_with_ai(current_chunk, file_type)
            if converted:
                done_chunks.append("    " + converted.replace("\n", "\n    "))
                remaining_chunks.pop(0)
                edited_count += 1
                file_changed = True
                print(f"✅ સફળતાપૂર્વક નવા ફોર્મેટમાં ફેરવાઈ ગયું!", flush=True)
                time.sleep(3)
            else:
                print(f"❌ એરર આવી, આ પ્રકરણ આવતા રનમાં ફરી પ્રયાસ થશે.", flush=True)
                break

        if file_changed:
            write_formatted_js(file_path, var_name, done_chunks)
            if remaining_chunks:
                pending_state[file_path] = {
                    "var_name": var_name,
                    "done_chunks": done_chunks,
                    "remaining_chunks": remaining_chunks
                }
            else:
                pending_state.pop(file_path, None)
                print(f"🎉 આખી ફાઇલ પૂર્ણ થઈ ગઈ: {file_path}", flush=True)

            save_pending(pending_state)

    if edited_count == 0:
        print("🎉 ધોરણ 7 ના તમામ MCQs અને MatchPairs પહેલેથી જ નવા ફોર્મેટમાં તૈયાર છે!", flush=True)

if __name__ == "__main__":
    process_files()
        
