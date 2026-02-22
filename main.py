import os
import json
import uuid
import re
from typing import List, Dict, Any, Optional
from fastapi import FastAPI, HTTPException, Body
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from openai import OpenAI
from dotenv import load_dotenv
import mysql.connector

# .env dosyasından API anahtarını yükle
load_dotenv()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

app = FastAPI()

# CORS Ayarları
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- Veri Modelleri ---
class ProjectDefinition(BaseModel):
    domain: str
    primary_entity: str
    constraint_rule: str
    advanced_feature: str
    security_access_control: str
    reporting_requirement: str
    common_tasks: str


# --- DATABASE AYARLARI (XAMPP) ---
DB_CONFIG = {
    "host": "localhost",
    "user": "root",
    "password": "",
    "database": "logistics and batch tracking system"
}


def get_db_connection():
    """Veritabanı bağlantısı oluşturur, yoksa veritabanını yaratır."""
    try:
        # 1. Önce veritabanı ismini belirtmeden bağlan
        conn = mysql.connector.connect(host=DB_CONFIG["host"], user=DB_CONFIG["user"], password=DB_CONFIG["password"])
        cursor = conn.cursor()
        cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{DB_CONFIG['database']}`")
        conn.close()

        # 2. Şimdi oluşturulan veritabanına bağlan
        conn = mysql.connector.connect(
            host=DB_CONFIG["host"],
            user=DB_CONFIG["user"],
            password=DB_CONFIG["password"],
            database=DB_CONFIG["database"]
        )
        return conn
    except mysql.connector.Error as err:
        print(f"Veritabanı Bağlantı Hatası: {err}")
        return None


def init_db_table():
    """Business Rules tablosunu oluşturur."""
    conn = get_db_connection()
    if conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS project_business_rules (
                id INT AUTO_INCREMENT PRIMARY KEY,
                project_id VARCHAR(50),
                br_id VARCHAR(10),
                rule_type VARCHAR(50),
                statement TEXT,
                er_component VARCHAR(50),
                implementation_tip TEXT,
                rationale TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()
        conn.close()


def execute_generated_sql_script(sql_script: str):
    """SQL kodunu veritabanında çalıştırır (Stage 7 için)."""
    conn = get_db_connection()
    if not conn: return {"status": "error", "message": "DB Bağlantısı yok"}

    try:
        cursor = conn.cursor()
        # Markdown temizliği
        clean_sql = sql_script.replace("```sql", "").replace("```", "").strip()
        commands = clean_sql.split(';')

        executed_count = 0
        for command in commands:
            if command.strip():
                try:
                    cursor.execute(command)
                    executed_count += 1
                except mysql.connector.Error as err:
                    print(f"SQL Hata: {err}")

        conn.commit()
        return {"status": "success", "message": f"{executed_count} komut çalıştırıldı."}
    except Exception as e:
        return {"status": "error", "message": str(e)}
    finally:
        conn.close()


# --- Dosya Sistemi Yardımcıları ---
DB_FOLDER = "db_storage"
if not os.path.exists(DB_FOLDER):
    os.makedirs(DB_FOLDER)


def get_project_file(project_id: str):
    return os.path.join(DB_FOLDER, f"{project_id}.json")


def save_project_data(project_id: str, data: Dict):
    with open(get_project_file(project_id), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)


def load_project_data(project_id: str) -> Dict:
    filepath = get_project_file(project_id)
    if not os.path.exists(filepath): return {}
    with open(filepath, "r", encoding="utf-8") as f: return json.load(f)


# --- API Endpoints ---

@app.post("/api/start-project")
async def start_project(project: ProjectDefinition):
    project_id = str(uuid.uuid4())
    data = {
        "project_id": project_id,
        "definition": project.dict(),
        "business_rules": [],
        "er_model": {},
        "normalization": {},
        "sql_code": ""
    }
    save_project_data(project_id, data)
    return {"project_id": project_id, "message": "Proje başlatıldı."}


@app.post("/api/stage1-2/generate-rules")
async def generate_business_rules(project_id: str = Body(..., embed=True)):
    data = load_project_data(project_id)
    if not data: raise HTTPException(status_code=404, detail="Proje bulunamadı")
    definition = data["definition"]

    prompt = f"""
    You are a database design assistant.
    Project: {definition['domain']}
    Constraint: {definition['constraint_rule']}

    Extract business rules strictly in JSON format. The output must be a list of objects:
    br_id, type (S, O, T, Y), statement, er_component (E, R, A, C), implementation_tip, rationale.
    Start BR-IDs from BR-01.
    """

    try:
        response = client.chat.completions.create(
            model="gpt-4-turbo",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7
        )
        content = response.choices[0].message.content
        if "```json" in content: content = content.split("```json")[1].split("```")[0]

        rules = json.loads(content)
        data["business_rules"] = rules
        save_project_data(project_id, data)

        return {"rules": rules, "message": "Rules generated within JSON."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/stage2/save-rules-db")
async def save_rules_to_db_manual(project_id: str = Body(..., embed=True)):
    data = load_project_data(project_id)
    rules = data.get("business_rules", [])
    if not rules:
        return {"status": "warning", "message": "No rules to save."}

    init_db_table()
    conn = get_db_connection()
    if not conn:
        raise HTTPException(status_code=500, detail="Database Connection Failed")

    try:
        cursor = conn.cursor()
        sql = """
            INSERT INTO project_business_rules 
            (project_id, br_id, rule_type, statement, er_component, implementation_tip, rationale)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """
        val = []
        for r in rules:
            val.append((
                project_id,
                r.get('br_id'),
                r.get('type'),
                r.get('statement'),
                r.get('er_component'),
                r.get('implementation_tip', ''),
                r.get('rationale', '')
            ))

        cursor.executemany(sql, val)
        conn.commit()
        return {"status": "success", "message": f"{len(rules)} rules saved to XAMPP."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        conn.close()


@app.post("/api/stage3/generate-er-model")
async def generate_er_model(project_id: str = Body(..., embed=True)):
    data = load_project_data(project_id)
    rules = data.get("business_rules", [])

    prompt = f"""
    Based on Rules: {json.dumps(rules)}

    Create a detailed ER Model JSON structure.
    Output MUST include two keys: "tables" and "relationships".

    Format:
    {{
      "tables": [ 
          {{ "table_name": "Name", "columns": [ {{ "name": "col", "data_type": "TYPE", "constraints": "PK, FK, etc" }} ] }} 
      ],
      "relationships": [
          {{ "source": "TableName1", "target": "TableName2", "type": "1:N", "label": "has" }},
          {{ "source": "TableName1", "target": "TableName3", "type": "1:1", "label": "manages" }}
      ]
    }}

    IMPORTANT: Use strict relationship types: "1:1", "1:N", "N:1", "M:N".
    """

    try:
        response = client.chat.completions.create(model="gpt-4-turbo", messages=[{"role": "user", "content": prompt}])
        content = response.choices[0].message.content
        if "```json" in content: content = content.split("```json")[1].split("```")[0]
        er_model = json.loads(content)
        data["er_model"] = er_model
        save_project_data(project_id, data)
        return er_model
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# --- STAGE 4: MISSING RULES ---

@app.post("/api/stage4/detect-missing")
async def detect_missing_rules(project_id: str = Body(..., embed=True)):
    data = load_project_data(project_id)
    rules = data.get("business_rules", [])

    prompt = f"""
    You are a Database Analyst checking for missing requirements.
    Existing Rules: {json.dumps(rules)}

    TASK: Identify missing business rules, edge cases, or constraints.
    CRITICAL: If rule updates existing logic, return existing "related_br_id" (e.g., "BR-02"). If new, return "NEW".

    Return JSON List:
    [
      {{ "missing_rule": "...", "related_br_id": "...", "solution_question": "..." }}
    ]
    """

    try:
        response = client.chat.completions.create(model="gpt-4-turbo", messages=[{"role": "user", "content": prompt}])
        content = response.choices[0].message.content
        if "```json" in content: content = content.split("```json")[1].split("```")[0]
        return json.loads(content)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/stage4/add-rule")
async def add_missing_rule(
        project_id: str = Body(..., embed=True),
        new_rule_text: str = Body(..., embed=True),
        related_br_id: str = Body(..., embed=True)
):
    data = load_project_data(project_id)
    rules = data.get("business_rules", [])

    conn = get_db_connection()
    cursor = conn.cursor() if conn else None

    action_performed = "INSERT"
    target_rule = {}
    rule_index = -1

    if related_br_id and related_br_id.strip().upper() != "NEW":
        for i, rule in enumerate(rules):
            if rule["br_id"] == related_br_id.strip():
                rule_index = i
                break

    if rule_index != -1:
        # UPDATE
        action_performed = "UPDATE"
        existing_rule = rules[rule_index]
        updated_statement = existing_rule["statement"].strip() + " " + new_rule_text.strip()
        rules[rule_index]["statement"] = updated_statement
        rules[rule_index]["implementation_tip"] += " | Expanded via Stage 4."
        target_rule = rules[rule_index]
    else:
        # INSERT
        action_performed = "INSERT"
        last_id_num = 0
        if rules:
            try:
                last_id_str = rules[-1]["br_id"]
                last_id_num = int(re.search(r'\d+', last_id_str).group())
            except:
                last_id_num = len(rules)

        new_id = f"BR-{str(last_id_num + 1).zfill(2)}"
        target_rule = {
            "br_id": new_id, "type": "S", "statement": new_rule_text,
            "er_component": "C", "implementation_tip": "Added via Missing Rule Detection",
            "rationale": "Identified gap."
        }
        rules.append(target_rule)

    data["business_rules"] = rules
    save_project_data(project_id, data)

    db_msg = "Saved to JSON only."
    if conn:
        try:
            if action_performed == "UPDATE":
                sql = "UPDATE project_business_rules SET statement = %s, implementation_tip = %s WHERE project_id = %s AND br_id = %s"
                val = (target_rule["statement"], target_rule["implementation_tip"], project_id, target_rule["br_id"])
                cursor.execute(sql, val)
                db_msg = f"Rule {target_rule['br_id']} Updated in DB."
            else:
                sql = "INSERT INTO project_business_rules (project_id, br_id, rule_type, statement, er_component, implementation_tip, rationale) VALUES (%s, %s, %s, %s, %s, %s, %s)"
                val = (project_id, target_rule.get('br_id'), target_rule.get('type'), target_rule.get('statement'),
                       target_rule.get('er_component'), target_rule.get('implementation_tip', ''),
                       target_rule.get('rationale', ''))
                cursor.execute(sql, val)
                db_msg = f"Rule {target_rule['br_id']} Inserted into DB."
            conn.commit()
        except Exception as e:
            db_msg = f"DB Error: {str(e)}"
        finally:
            conn.close()

    return {"message": "Processed successfully", "rule": target_rule, "action": action_performed, "db_status": db_msg}


@app.post("/api/stage5/normalize")
async def normalize_process(project_id: str = Body(..., embed=True)):
    data = load_project_data(project_id)
    definition = data.get("definition", {})
    rules = json.dumps(data.get("business_rules", []))

    prompt = f"""
    Act as a Database Architect.
    Domain: {definition.get("domain")}
    Rules: {rules}
    Perform normalization (0NF -> 3NF).
    Return JSON: {{"0nf": "<html>...", "1nf": "<html>...", "2nf": "<html>...", "3nf": "<html>..."}}
    """
    try:
        response = client.chat.completions.create(model="gpt-4-turbo", messages=[{"role": "user", "content": prompt}])
        content = response.choices[0].message.content
        if "```json" in content: content = content.split("```json")[1].split("```")[0]
        norm_res = json.loads(content)
        data["normalization"] = norm_res
        save_project_data(project_id, data)
        return norm_res
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# --- STAGE 6: DIAGRAM (DÜZELTİLMİŞ) ---

@app.post("/api/stage6/diagram-code")
async def generate_mermaid_code(project_id: str = Body(..., embed=True)):
    data = load_project_data(project_id)
    er_model = data.get("er_model", {})

    lines = ["erDiagram"]

    # 1. Tabloları Çiz
    for t in er_model.get("tables", []):
        # Mermaid'de boşluklar hataya sebep olur, onları alt çizgi yapıyoruz
        t_name = re.sub(r'[^a-zA-Z0-9_]', '_', t["table_name"].strip())

        lines.append(f"    {t_name} {{")
        for c in t.get("columns", []):
            c_name = re.sub(r'[^a-zA-Z0-9_]', '_', c["name"].strip())
            c_type = re.sub(r'[^a-zA-Z0-9]', '', c["data_type"].strip())

            # Key Constraint (PK/FK)
            constraints = c.get("constraints", "")
            key_label = "PK" if "PK" in constraints else ("FK" if "FK" in constraints else "")

            lines.append(f"        {c_type} {c_name} {key_label}")
        lines.append("    }")

    # 2. İlişkileri Çiz (1:N, 1:1, M:N Desteği)
    for r in er_model.get("relationships", []):
        # Kaynak ve Hedef isimlerini temizle
        source = re.sub(r'[^a-zA-Z0-9_]', '_', r["source"].strip())
        target = re.sub(r'[^a-zA-Z0-9_]', '_', r["target"].strip())
        label = r.get("label", "related").replace('"', '')

        # İlişki Tipine Göre Ok Seçimi
        rel_type = r.get("type", "1:N")
        arrow = "||--o{"  # Varsayılan (1:N)

        if rel_type == "1:1":
            arrow = "||--||"
        elif rel_type == "1:N":
            arrow = "||--o{"
        elif rel_type == "N:1":
            arrow = "}o--||"
        elif rel_type == "M:N":
            arrow = "}o--o{"

        lines.append(f'    {source} {arrow} {target} : "{label}"')

    return {"mermaid_code": "\n".join(lines)}


@app.post("/api/stage7/generate-sql")
async def generate_sql(project_id: str = Body(..., embed=True)):
    data = load_project_data(project_id)
    er_model = data.get("er_model", {})
    rules = data.get("business_rules", [])
    prompt = f"""
    Generate valid MySQL SQL script.
    Schema: {json.dumps(er_model)}
    Rules: {json.dumps(rules)}
    Return ONLY SQL code.
    """
    try:
        response = client.chat.completions.create(model="gpt-4-turbo", messages=[{"role": "user", "content": prompt}])
        sql_code = response.choices[0].message.content.replace("```sql", "").replace("```", "").strip()
        data["sql_code"] = sql_code
        save_project_data(project_id, data)
        db_res = execute_generated_sql_script(sql_code)
        return {"sql_code": sql_code, "db_execution": db_res}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn

    # PORT 8001
    uvicorn.run(app, host="127.0.0.1", port=8001)