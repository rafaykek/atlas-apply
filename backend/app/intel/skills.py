"""Skills taxonomy (canonical name + aliases + category + parent), requirement extraction with section detection
("Requirements" / "Nice to have" ...), and the candidate's skill set from the knowledge base."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.profile.schema import ProfileData


@dataclass(frozen=True)
class Skill:
    name: str
    category: str
    aliases: tuple[str, ...]
    parent: str | None = None
    case_sensitive: tuple[str, ...] = ()  # aliases that must match case exactly ("Go", "React", "dbt")


def _s(name: str, category: str, aliases: str = "", parent: str | None = None, cs: str = "") -> Skill:
    al = tuple(a.strip() for a in aliases.split("|") if a.strip())
    return Skill(name, category, (name, *al), parent, tuple(c for c in cs.split("|") if c))


TAXONOMY: list[Skill] = [
    # --- AI / LLM ---------------------------------------------------------------------------------
    _s("LLM", "ai", "LLMs|large language models?|large-language models?|foundation models?|GenAI|generative AI|Gen AI"),
    _s("RAG", "ai", "retrieval[- ]augmented generation|retrieval augmented|retrieval-augmented", "LLM", cs="RAG"),
    _s("LangChain", "ai", "Lang Chain", "LLM Frameworks"),
    _s("LangGraph", "ai", "Lang Graph", "LLM Frameworks"),
    _s("LlamaIndex", "ai", "Llama Index|llama_index|GPT Index", "LLM Frameworks"),
    _s("CrewAI", "ai", "Crew AI", "LLM Frameworks"),
    _s("AutoGen", "ai", "", "LLM Frameworks"),
    _s("DSPy", "ai", "", "LLM Frameworks"),
    _s("MCP", "ai", "Model Context Protocol|MCP servers?", cs="MCP"),
    _s("AI Agents", "ai", "agents|agentic|agentic AI|agentic systems|AI agents?|autonomous agents?|LLM agents?|"
                          "tool[- ]calling|function[- ]calling|tool use|agent frameworks?|agentic workflows?"),
    _s("Multi-Agent Systems", "ai", "multi[- ]agent systems?|multi[- ]agent architectures?|multi[- ]agent workflows?|"
                                   "multi[- ]agent|multiagent",
       "AI Agents"),
    _s("Prompt Engineering", "ai", "prompt engineering|prompt design|prompting|prompt optimi[sz]ation"),
    _s("Fine-Tuning", "ai", "fine[- ]?tuning|fine[- ]tune|finetune|LoRA|QLoRA|PEFT|SFT|instruction tuning"),
    _s("RLHF", "ai", "reinforcement learning from human feedback|DPO|RLAIF", cs="DPO"),
    _s("LLM Evaluation", "ai", "evals|LLM evals?|LLM evaluation|model evaluation|evaluation frameworks?|"
                               "evaluation harness|Model Evaluation"),
    _s("Embeddings", "ai", "embedding models?|vector embeddings|text embeddings|semantic search"),
    _s("Vector Databases", "ai", "vector databases?|vector DBs?|vector stores?|vector search"),
    _s("Pinecone", "ai", "", "Vector Databases"),
    _s("Weaviate", "ai", "", "Vector Databases"),
    _s("Qdrant", "ai", "", "Vector Databases"),
    _s("Milvus", "ai", "", "Vector Databases"),
    _s("pgvector", "ai", "pg_vector", "Vector Databases"),
    _s("FAISS", "ai", "", "Vector Databases"),
    _s("ChromaDB", "ai", "Chroma DB|Chroma", "Vector Databases", cs="Chroma"),
    _s("OpenAI API", "ai", "OpenAI|GPT-4o?|GPT-5|ChatGPT API|GPT models", "LLM APIs"),
    _s("Anthropic Claude", "ai", "Anthropic|Claude", "LLM APIs", cs="Claude"),
    _s("Gemini", "ai", "Google Gemini", "LLM APIs", cs="Gemini"),
    _s("Hugging Face", "ml", "HuggingFace|HF Transformers|HF Hub"),
    _s("vLLM", "ai", "", "LLM Serving"),
    _s("Ollama", "ai", "", "LLM Serving"),
    _s("NLP", "ml", "natural language processing", cs="NLP"),
    # --- ML -------------------------------------------------------------------------------------------
    _s("Machine Learning", "ml", "ML|machine-learning", cs="ML"),
    _s("Deep Learning", "ml", "deep-learning|neural networks"),
    _s("PyTorch", "ml", "Torch", "Deep Learning"),
    _s("TensorFlow", "ml", "Tensor Flow|TF2|Keras", "Deep Learning"),
    _s("JAX", "ml", "", "Deep Learning", cs="JAX"),
    _s("scikit-learn", "ml", "sklearn|scikit learn|scikit", "Machine Learning"),
    _s("Transformers", "ml", "transformer models?|transformer architectures?|Vision Transformers?|ViT", "Deep Learning",
       cs="Transformers|ViT"),
    _s("Computer Vision", "ml", "computer-vision|image processing|object detection|image recognition", cs=""),
    _s("YOLO", "ml", "YOLOv\\d+", "Computer Vision", cs="YOLO"),
    _s("OpenCV", "ml", "Open CV|cv2", "Computer Vision"),
    _s("MLOps", "ml", "ML Ops|ML ops|ML platform|model deployment|model serving"),
    _s("MLflow", "ml", "ML flow"),
    _s("CUDA", "ml", "", cs="CUDA"),
    _s("Pandas", "data", "", cs="Pandas|pandas"),
    _s("NumPy", "data", "numpy"),
    # --- backend ----------------------------------------------------------------------------------------
    _s("Python", "backend", "Python3|Python 3"),
    _s("FastAPI", "backend", "Fast API", "Python"),
    _s("Django", "backend", "Django REST Framework|DRF", "Python"),
    _s("Flask", "backend", "", "Python"),
    _s("Celery", "backend", "", "Python"),
    _s("Pydantic", "backend", "", "Python"),
    _s("Node.js", "backend", "NodeJS|Node JS|Node", cs="Node"),
    _s("TypeScript", "backend", "TS", cs="TS"),
    _s("JavaScript", "backend", "JS|ECMAScript|JavaScript/TypeScript", cs="JS"),
    _s("Go", "backend", "Golang|Go lang", cs="Go"),
    _s("Java", "backend", "", cs="Java"),
    _s("Kotlin", "backend"),
    _s("Scala", "backend", "", cs="Scala"),
    _s("Rust", "backend", "", cs="Rust"),
    _s("C++", "backend", "CPP|C\\+\\+"),
    _s("C#", "backend", "C Sharp|\\.NET|dotnet", cs="C#"),
    _s("Ruby", "backend", "Ruby on Rails|Rails", cs="Ruby|Rails"),
    _s("PHP", "backend", "Laravel", cs="PHP"),
    _s("REST APIs", "backend", "REST|RESTful|REST API|RESTful APIs?|API design", cs="REST"),
    _s("GraphQL", "backend"),
    _s("gRPC", "backend", "", cs="gRPC|GRPC"),
    _s("Microservices", "backend", "micro-services|microservice architecture|service-oriented architecture"),
    _s("WebSockets", "backend", "Web Sockets|WebSocket|socket\\.io"),
    _s("Distributed Systems", "backend", "distributed computing|distributed architectures?"),
    _s("Event-Driven Architecture", "backend", "event[- ]driven|message queues?|RabbitMQ|SQS|Pub/Sub"),
    # --- data ---------------------------------------------------------------------------------------------
    _s("SQL", "data", "", cs="SQL"),
    _s("PostgreSQL", "data", "Postgres|Postgre SQL|PSQL", "SQL"),
    _s("MySQL", "data", "My SQL|MariaDB", "SQL"),
    _s("MongoDB", "data", "Mongo DB|Mongo", "NoSQL", cs="Mongo"),
    _s("Redis", "data"),
    _s("Elasticsearch", "data", "Elastic Search|OpenSearch|ELK"),
    _s("Kafka", "data", "Apache Kafka", "Event-Driven Architecture"),
    _s("Spark", "data", "Apache Spark|PySpark", "Data Engineering", cs="Spark|PySpark"),
    _s("Airflow", "data", "Apache Airflow", "Data Engineering"),
    _s("dbt", "data", "data build tool", "Data Engineering", cs="dbt|DBT"),
    _s("Snowflake", "data", "", "Data Engineering", cs="Snowflake"),
    _s("BigQuery", "data", "Big Query", "Data Engineering"),
    _s("Databricks", "data", "", "Data Engineering"),
    _s("Data Pipelines", "data", "ETL|ELT|data pipelines?|data ingestion|data processing pipelines?", "Data Engineering",
       cs="ETL|ELT"),
    # --- cloud / infra --------------------------------------------------------------------------------------
    _s("Azure", "cloud", "Microsoft Azure|Azure Cloud", "Cloud"),
    _s("AWS", "cloud", "Amazon Web Services|EC2|S3|ECS|EKS|SageMaker|Bedrock", "Cloud", cs="AWS|EC2|S3|ECS|EKS"),
    _s("GCP", "cloud", "Google Cloud|Google Cloud Platform|Vertex AI", "Cloud", cs="GCP"),
    _s("Docker", "cloud", "containers|containeri[sz]ation|containeri[sz]ed"),
    _s("Kubernetes", "cloud", "K8s|EKS|AKS|GKE|Helm", cs="EKS|AKS|GKE"),
    _s("Terraform", "cloud", "infrastructure as code|IaC|Pulumi|Bicep", cs="IaC"),
    _s("CI/CD", "cloud", "CI / CD|continuous integration|continuous delivery|continuous deployment|GitHub Actions|"
                         "GitLab CI|Jenkins|Azure DevOps|CircleCI", cs="CI/CD"),
    _s("Serverless", "cloud", "serverless|FaaS"),
    _s("Azure Functions", "cloud", "Azure Function Apps?|Function Apps?", "Serverless"),
    _s("AWS Lambda", "cloud", "Lambda functions|Lambda", "Serverless", cs="Lambda"),
    _s("Linux", "cloud", "Unix|bash|shell scripting"),
    _s("Observability", "cloud", "Prometheus|Grafana|Datadog|OpenTelemetry|monitoring and alerting"),
    _s("Git", "tools", "GitHub|GitLab|version control", cs="Git|GitHub|GitLab"),
    # --- frontend --------------------------------------------------------------------------------------------
    _s("React", "frontend", "React\\.js|ReactJS|React JS", cs="React"),
    _s("Next.js", "frontend", "NextJS|Next JS", "React"),
    _s("Vue", "frontend", "Vue\\.js|VueJS|Nuxt", cs="Vue"),
    _s("Angular", "frontend", "", cs="Angular"),
    _s("HTML/CSS", "frontend", "HTML|CSS|Tailwind|TailwindCSS", cs="HTML|CSS"),
    # --- automation -----------------------------------------------------------------------------------------
    _s("Workflow Automation", "ai", "workflow automation|AI automation|process automation|AI Workflow Automation|"
                                    "n8n|Zapier|Make\\.com|RPA", cs="RPA"),
]
SKILLS_BY_NAME: dict[str, Skill] = {s.name: s for s in TAXONOMY}
# group parents that are not themselves skills
_VIRTUAL_PARENTS = {"LLM Frameworks", "LLM APIs", "LLM Serving", "Cloud", "Data Engineering", "NoSQL"}
_RELATED = {  # partial credit between siblings / close substitutes
    frozenset({"PostgreSQL", "MySQL"}): 0.8,
    frozenset({"Azure", "AWS"}): 0.5, frozenset({"Azure", "GCP"}): 0.5, frozenset({"AWS", "GCP"}): 0.5,
    frozenset({"FastAPI", "Flask"}): 0.7, frozenset({"FastAPI", "Django"}): 0.5, frozenset({"Flask", "Django"}): 0.6,
    frozenset({"TypeScript", "JavaScript"}): 0.8, frozenset({"PyTorch", "TensorFlow"}): 0.6,
    frozenset({"LangChain", "LlamaIndex"}): 0.7, frozenset({"LangGraph", "CrewAI"}): 0.6,
    frozenset({"LangGraph", "AutoGen"}): 0.6, frozenset({"AWS Lambda", "Azure Functions"}): 0.7,
    frozenset({"Kubernetes", "Docker"}): 0.4, frozenset({"Next.js", "React"}): 0.7,
}


def _alias_pattern(alias: str) -> str:
    # aliases may contain a few regex fragments (\d+, \., [- ]); plain words are escaped
    if re.search(r"[\[\\?]|\(\?", alias):
        core = alias
    else:
        core = re.escape(alias).replace(r"\ ", r"[\s-]+")
    return rf"(?<![\w.+#/-]){core}(?![\w+#]|\.(?:js|net)\b)"


@lru_cache(maxsize=1)
def _compiled() -> list[tuple[Skill, re.Pattern[str], re.Pattern[str] | None]]:
    out = []
    for sk in TAXONOMY:
        ci = [a for a in sk.aliases if a not in sk.case_sensitive]
        cs = [a for a in sk.aliases if a in sk.case_sensitive]
        rx_ci = re.compile("|".join(_alias_pattern(a) for a in ci), re.IGNORECASE) if ci else None
        rx_cs = re.compile("|".join(_alias_pattern(a) for a in cs)) if cs else None
        out.append((sk, rx_ci, rx_cs))  # type: ignore[arg-type]
    return out


_GO_CONTEXT = re.compile(r"(?:[,/(]\s*|\band\s+|\bor\s+|\bin\s+|\bwith\s+)Go\b|\bGo(?=\s*[,/)]|\s+(?:and|or)\b|"
                         r"\s+(?:programming|language|services|microservices|backend|code|developer|engineer))")


def find_skills(text: str | None) -> list[str]:
    """Canonical skills mentioned in ``text`` (ordered by first occurrence)."""
    if not text:
        return []
    found: dict[str, int] = {}
    for sk, rx_ci, rx_cs in _compiled():
        pos = None
        for rx in (rx_ci, rx_cs):
            if rx is None:
                continue
            m = rx.search(text)
            if m and (pos is None or m.start() < pos):
                if sk.name == "Go" and rx is rx_cs and not _GO_CONTEXT.search(text):
                    continue
                if sk.name == "AI Agents" and m.group(0).lower() == "agents" and re.search(
                        r"\b(?:customer|support|sales|travel|real estate|insurance)\s+agents\b", text, re.I) \
                        and not re.search(r"\b(?:AI|LLM|autonomous|software)\s+agents?\b|agentic", text, re.I):
                    continue
                pos = m.start()
        if pos is not None:
            found[sk.name] = pos
    # "Model Context Protocol" etc. map onto the same canonical name; drop umbrella dupes
    return [name for name, _ in sorted(found.items(), key=lambda kv: kv[1])]


# --------------------------------------------------------------------------------------------------
# Section detection
# --------------------------------------------------------------------------------------------------

_REQUIRED_HEAD = re.compile(
    r"^(?:requirements?|qualifications?|minimum\s+qualifications?|basic\s+qualifications?|required\s+qualifications?|"
    r"what\s+you['’]?ll\s+(?:need|bring)|what\s+you\s+bring|what\s+we['’]?re\s+looking\s+for|what\s+we\s+are\s+looking\s+for|"
    r"who\s+you\s+are|you\s+have|you['’]ll\s+have|about\s+you|must[- ]haves?|required\s+skills|skills\s*(?:&|and)\s*"
    r"experience|your\s+profile|your\s+background|what\s+you\s+need|you\s+should\s+have|key\s+skills|skills|"
    r"experience|ideal\s+candidate|the\s+ideal\s+candidate|your\s+skills|tech\s+stack|our\s+stack|technologies|"
    r"what\s+we\s+expect|we\s+expect|profile|you\s+are|you\s+bring|competencies)\b", re.I)
_NICE_HEAD = re.compile(
    r"^(?:nice[- ]to[- ]haves?|bonus(?:\s+points)?|preferred(?:\s+qualifications?|\s+skills)?|pluses|plus|"
    r"it['’]?s\s+a\s+plus|even\s+better|extra\s+credit|desirable|ideally|good\s+to\s+have|would\s+be\s+great|"
    r"not\s+required\s+but|optional|additional\s+qualifications|great\s+to\s+have|brownie\s+points|"
    r"bonus\s+if|you\s+might\s+also\s+have|we['’]d\s+love\s+(?:it\s+)?if)\b", re.I)
_OTHER_HEAD = re.compile(
    r"^(?:about\s+(?:us|the\s+company|the\s+team|the\s+role|this\s+role)|who\s+we\s+are|benefits|perks|what\s+we\s+offer|"
    r"why\s+join|why\s+us|compensation|salary|our\s+values|the\s+team|equal\s+opportunity|how\s+to\s+apply|"
    r"interview\s+process|our\s+mission|company\s+description|life\s+at|location)\b", re.I)
_ROLE_HEAD = re.compile(r"^(?:responsibilities|what\s+you['’]?ll\s+do|what\s+you\s+will\s+do|the\s+role|your\s+role|"
                        r"in\s+this\s+role|your\s+impact|key\s+responsibilities|duties|day[- ]to[- ]day|"
                        r"what\s+you['’]?ll\s+work\s+on|the\s+job|role\s+description|job\s+description)\b", re.I)
_INLINE_NICE = re.compile(r"\b(?:is\s+a\s+(?:big\s+)?plus|are\s+a\s+plus|a\s+plus\b|nice[- ]to[- ]have|bonus|preferred|"
                          r"ideally|desirable|would\s+be\s+(?:great|nice|a\s+plus)|advantageous|an\s+advantage|"
                          r"good\s+to\s+have|not\s+required|familiarity\s+with\b.*\bhelpful|helpful)\b", re.I)


def _heading(line: str) -> str | None:
    stripped = line.strip()
    if re.match(r"^(?:[-•●▪◦–]|\*(?!\*)|\d+[.)])\s", stripped):
        return None  # bullet items are content, not headings
    head_part = stripped.split(":", 1)[0] if ":" in stripped else stripped
    clean = head_part.strip("#*_-–• \t").strip()
    if not clean or len(clean) > 70:
        return None
    explicit = ":" in stripped or stripped.startswith("#") or stripped.startswith("**")
    for kind, rx in (("nice", _NICE_HEAD), ("other", _OTHER_HEAD), ("role", _ROLE_HEAD), ("required", _REQUIRED_HEAD)):
        m = rx.match(clean)
        if not m:
            continue
        whole = m.end() >= len(clean.rstrip("?!. "))
        if whole or (explicit and len(clean.split()) <= 8) or (len(clean.split()) <= 6 and kind != "required"):
            return kind
    return None


def extract_skills(description_text: str | None) -> tuple[list[str], list[str]]:
    """(required, nice_to_have) canonical skills, using section headings with a sensible fallback.

    Skills under requirement/responsibility sections count as required, unless the sentence marks them as a
    plus; "Nice to have"/"Bonus"/"Preferred" sections count as nice-to-have. Benefits/about-us text is ignored
    when sections exist. Without any recognisable section everything is required except "... is a plus" lines.
    """
    if not description_text:
        return [], []
    lines = description_text.splitlines()
    section = None
    sections_found = False
    req: list[str] = []
    nice: list[str] = []
    other: list[str] = []
    for line in lines:
        head = _heading(line)
        rest = line
        if head is not None:
            sections_found = True
            section = head
            # inline heading "Requirements: Python, Go"
            if ":" in line:
                rest = line.split(":", 1)[1]
            else:
                continue
        for part in re.split(r"(?<=[.!?;])\s+", rest):
            sub = _heading(part) if ":" in part else None
            if sub is not None:
                section = sub
                part = part.split(":", 1)[1]
            skills = find_skills(part)
            if not skills:
                continue
            if section == "nice":
                target = nice
            elif section == "other":
                target = other
            else:
                target = nice if _INLINE_NICE.search(part) else req
            for sk in skills:
                if sk not in target:
                    target.append(sk)
    if not sections_found:
        req, nice = [], []
        for sentence in re.split(r"(?<=[.!?])\s+|\n", description_text):
            skills = find_skills(sentence)
            target = nice if _INLINE_NICE.search(sentence) else req
            for sk in skills:
                if sk not in target:
                    target.append(sk)
    if not req and not nice and other:
        req = other  # only the company blurb mentions technologies
    nice = [s for s in nice if s not in req]
    return req, nice


# --------------------------------------------------------------------------------------------------
# Candidate skills
# --------------------------------------------------------------------------------------------------


def canonicalize(name: str) -> list[str]:
    """Map a free-form skill string ("JavaScript/TypeScript", "Model Context Protocol") to canonical names."""
    if not name:
        return []
    if name in SKILLS_BY_NAME:
        return [name]
    hits = find_skills(name)
    if hits:
        return hits
    return []


def with_parents(skills: set[str]) -> set[str]:
    out = set(skills)
    for s in skills:
        sk = SKILLS_BY_NAME.get(s)
        while sk is not None and sk.parent:
            out.add(sk.parent)
            sk = SKILLS_BY_NAME.get(sk.parent)
    return out


def candidate_skills(profile: ProfileData) -> set[str]:
    """Canonical skills evidenced anywhere in the knowledge base (CV skills, highlights, tech, fact tags/text)."""
    raw: list[str] = []
    texts: list[str] = [profile.cv.summary]
    for g in profile.cv.skills:
        raw.extend(g.skills)
    for e in profile.cv.experience:
        raw.extend(e.tech)
        texts.append(e.context)
        for h in e.highlights:
            raw.extend(h.skills)
            texts.append(h.text)
    for p in profile.cv.projects:
        raw.extend(p.tech)
        for h in p.highlights:
            raw.extend(h.skills)
            texts.append(h.text)
    for f in profile.facts:
        raw.extend(f.tags)
        texts.append(f.text)
    out: set[str] = set()
    for r in raw:
        out.update(canonicalize(r))
    for t in texts:
        out.update(find_skills(t))
    return with_parents(out)


def skill_credit(required: str, have: set[str]) -> float:
    """1.0 exact, partial for close substitutes/siblings, 0 otherwise."""
    if required in have:
        return 1.0
    best = 0.0
    for h in have:
        r = _RELATED.get(frozenset({required, h}))
        if r:
            best = max(best, r)
    sk = SKILLS_BY_NAME.get(required)
    if sk and sk.parent:
        siblings = {s.name for s in TAXONOMY if s.parent == sk.parent and s.name != required}
        if siblings & have:
            best = max(best, 0.6 if sk.parent not in _VIRTUAL_PARENTS or sk.parent == "Vector Databases" else 0.5)
        if sk.parent in have and sk.parent not in _VIRTUAL_PARENTS:
            best = max(best, 0.5)
    return best


def skill_categories(skills: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for s in skills:
        sk: Any = SKILLS_BY_NAME.get(s)
        out.setdefault(sk.category if sk else "other", []).append(s)
    return out
