"""Example candidate: a fictional person used for tests, demos and a fresh install with no profile yet.

Zainab Hashmi, her employers, school, projects and every number below are invented and describe no real
person. Put your own profile in ``data/candidate/profile.json`` (ignored by git); see ``app/profile/seed.py``.
"""

from __future__ import annotations

from app.profile.schema import (
    ApplicationDefaults,
    Basics,
    Certification,
    Confirmation,
    CVData,
    Education,
    Experience,
    Fact,
    Highlight,
    Link,
    ProfileData,
    Project,
    SkillGroup,
)

CV = "cv:v1"
BRIEF = "user_brief"


def example_cv() -> CVData:
    return CVData(
        basics=Basics(
            name="Zainab Hashmi",
            headline="Machine Learning Engineer",
            city="Karachi",
            country="Pakistan",
            email="zainab@example.com",
            phone="+92-300-0000000",
            links=[
                Link(label="LinkedIn", url="https://linkedin.com/in/zh-example"),
                Link(label="GitHub", url="https://github.com/zh-example"),
            ],
        ),
        summary=(
            "Machine Learning Engineer with 7 years of experience across logistics, healthcare and e-commerce. "
            "Builds forecasting models, NLP systems and LLM document pipelines, and runs them as monitored "
            "production services."
        ),
        skills=[
            SkillGroup(name="Languages", skills=["Python", "SQL", "TypeScript", "Bash"]),
            SkillGroup(
                name="Machine Learning",
                skills=[
                    "PyTorch",
                    "scikit-learn",
                    "XGBoost",
                    "Time-Series Forecasting",
                    "NLP",
                    "Hugging Face Transformers",
                    "LoRA Fine-Tuning",
                    "Model Evaluation",
                ],
            ),
            SkillGroup(
                name="LLM Applications",
                skills=["RAG", "LangChain", "LangGraph", "Document Extraction", "Prompt Engineering",
                        "Agent Workflows"],
            ),
            SkillGroup(
                name="Data & MLOps",
                skills=["Airflow", "dbt", "MLflow", "Docker", "Kubernetes", "AWS", "GitHub Actions"],
            ),
            SkillGroup(name="Databases", skills=["PostgreSQL", "BigQuery", "Redis", "pgvector"]),
        ],
        experience=[
            Experience(
                id="exp-tidewater",
                company="Tidewater Logistics",
                company_aliases=["Tidewater"],
                title="Machine Learning Engineer",
                location="Karachi",
                start="2023-02",
                end=None,
                context="Freight-forwarding company; owns ML for its shipment-tracking and customs platform.",
                tech=["Python", "PyTorch", "LangGraph", "RAG", "Airflow", "MLflow", "AWS"],
                highlights=[
                    Highlight(
                        id="exp-tidewater-1",
                        text=(
                            "Built an LLM pipeline that extracts fields from bills of lading and customs forms, "
                            "replacing manual data entry for the operations team."
                        ),
                        skills=["Document Extraction", "LangGraph", "RAG"],
                    ),
                    Highlight(
                        id="exp-tidewater-2",
                        text=(
                            "Shipped a container-booking demand forecast that cut forecast error by 18% compared "
                            "with the previous spreadsheet method."
                        ),
                        skills=["Time-Series Forecasting", "XGBoost"],
                        metrics=["18%"],
                    ),
                    Highlight(
                        id="exp-tidewater-3",
                        text=(
                            "Moved model training and batch scoring to Airflow and MLflow on AWS, with scheduled "
                            "retraining and drift alerts."
                        ),
                        skills=["Airflow", "MLflow", "AWS"],
                    ),
                    Highlight(
                        id="exp-tidewater-4",
                        text=(
                            "Batched and cached extraction calls, cutting per-document processing time from "
                            "90 seconds to 12–15 seconds."
                        ),
                        skills=["Python", "Agent Workflows"],
                        metrics=["90 seconds to 12–15 seconds"],
                    ),
                ],
            ),
            Experience(
                id="exp-codecollective",
                company="Karachi Code Collective",
                title="Weekend Instructor – Machine Learning Foundations",
                location="Karachi",
                start="2024-09",
                end="2025-03",
                employment_type="part_time",
                tech=["Python", "scikit-learn"],
                highlights=[
                    Highlight(
                        id="exp-codecollective-1",
                        text=(
                            "Taught a 12-week machine learning foundations course for career switchers, covering "
                            "Python, scikit-learn and model evaluation."
                        ),
                        skills=["Python", "scikit-learn", "Model Evaluation"],
                        metrics=["12-week"],
                    )
                ],
            ),
            Experience(
                id="exp-saffron",
                company="Saffron Health",
                title="NLP Engineer",
                location="Karachi",
                start="2021-01",
                end="2023-01",
                tech=["NLP", "Hugging Face Transformers", "LoRA Fine-Tuning", "PyTorch"],
                highlights=[
                    Highlight(
                        id="exp-saffron-1",
                        text="Built NLP models that route clinical notes to the right specialty for hospital partners.",
                        skills=["NLP", "PyTorch"],
                    ),
                    Highlight(
                        id="exp-saffron-2",
                        text=(
                            "Fine-tuned transformer models with LoRA to extract medication names and dosages from "
                            "scanned prescriptions."
                        ),
                        skills=["LoRA Fine-Tuning", "Hugging Face Transformers"],
                    ),
                    Highlight(
                        id="exp-saffron-3",
                        text=(
                            "Set up an active-learning loop for a 40,000-note training set, halving the time "
                            "annotators spent labelling."
                        ),
                        skills=["Model Evaluation"],
                        metrics=["40,000-note"],
                    ),
                ],
            ),
            Experience(
                id="exp-induscart",
                company="IndusCart",
                company_aliases=["IndusCart Pvt Ltd"],
                title="Software Engineer",
                location="Karachi",
                start="2019-07",
                end="2020-12",
                highlights=[
                    Highlight(
                        id="exp-induscart-1",
                        text=(
                            "Built product search and recommendation features for an online marketplace, raising "
                            "search click-through by 9%."
                        ),
                        skills=["Python", "PostgreSQL"],
                        metrics=["9%"],
                    )
                ],
            ),
        ],
        education=[
            Education(
                id="edu-kic",
                institution="Karachi Institute of Computing (fictional)",
                degree="Bachelor of Science in Computer Science",
                location="Karachi",
                start="2015-09",
                end="2019-06",
                gpa="3.6/4.0",
                honors=["Best Final-Year Project Award"],
            )
        ],
        projects=[
            Project(
                id="proj-monsoon",
                name="Monsoon Watch – Urban Flood-Risk Alerts",
                context="Civic-tech hackathon project, later open-sourced",
                tech=["Python", "XGBoost", "PostgreSQL"],
                highlights=[
                    Highlight(
                        id="proj-monsoon-1",
                        text=(
                            "Built an XGBoost model that combines rainfall forecasts and drainage data to flag "
                            "streets at risk of flooding six hours ahead."
                        ),
                        skills=["XGBoost", "Time-Series Forecasting"],
                        metrics=["six hours"],
                    ),
                    Highlight(
                        id="proj-monsoon-2",
                        text="Published the alerts as a public map and SMS service backed by PostgreSQL.",
                        skills=["PostgreSQL"],
                    ),
                ],
            ),
            Project(
                id="proj-urdu-asr",
                name="Urdu Speech Recognition Fine-Tune",
                context="Personal project",
                tech=["PyTorch", "Hugging Face Transformers", "LoRA Fine-Tuning"],
                highlights=[
                    Highlight(
                        id="proj-urdu-asr-1",
                        text=(
                            "Fine-tuned an open speech-recognition model on 120 hours of public Urdu audio, "
                            "lowering word error rate from 41% to 27%."
                        ),
                        skills=["LoRA Fine-Tuning", "Hugging Face Transformers", "PyTorch"],
                        metrics=["120 hours", "41% to 27%"],
                    ),
                ],
            ),
        ],
        certifications=[
            Certification(name="AWS Certified Machine Learning – Specialty", issuer="Amazon Web Services",
                          date="2024-05"),
            Certification(name="Deep Learning Specialization", issuer="DeepLearning.AI", date="2021-03"),
        ],
    )


def example_profile() -> ProfileData:
    facts = [
        Fact(id="f-top5", text="Graduated in the top 5% of the BS Computer Science class.",
             relates_to="edu-kic", tags=["education", "honors"], metrics=["top 5%"]),
        Fact(id="f-society", text="Ran the university programming society's weekly Python workshops.",
             relates_to="edu-kic", tags=["education", "teaching"]),
        Fact(id="f-hackathon", text="Monsoon Watch won the city round of a civic-tech hackathon.",
             relates_to="proj-monsoon", tags=["award", "civic tech"]),
        Fact(id="f-tidewater-company", text="Tidewater Logistics is a freight forwarder with offices in Karachi and Dubai.",
             relates_to="exp-tidewater", tags=["company"]),
        Fact(id="f-tidewater-ownership", text="Is the main engineer for the ML systems at Tidewater Logistics.",
             relates_to="exp-tidewater", tags=["ownership"]),
        Fact(id="f-tidewater-agents",
             text="Built LLM agents that read bills of lading, customs declarations and carrier emails.",
             relates_to="exp-tidewater", tags=["agents", "document processing", "LLM"]),
        Fact(id="f-tidewater-stack",
             text="Works with LangGraph, RAG, PyTorch and AWS SageMaker in production.",
             relates_to="exp-tidewater", tags=["LangGraph", "RAG", "PyTorch", "AWS"]),
        Fact(id="f-tidewater-batching",
             text="Batched and cached LLM calls across shipments, substantially reducing processing time.",
             relates_to="exp-tidewater", tags=["performance", "agents"]),
        Fact(id="f-tidewater-aws",
             text="AWS experience: SageMaker, Lambda, ECS and S3 for model training and serving.",
             relates_to="exp-tidewater", tags=["AWS", "SageMaker", "Lambda", "ECS"]),
        Fact(id="f-tidewater-scale",
             text="The extraction pipeline processes about 3,000 shipping documents a day.",
             relates_to="exp-tidewater", tags=["scale", "impact"], metrics=["3,000"]),
        Fact(id="f-saffron-stack",
             text="Saffron Health services used Python, FastAPI, PostgreSQL and Docker.",
             relates_to="exp-saffron", tags=["FastAPI", "Python", "PostgreSQL", "Docker"]),
        Fact(id="f-induscart-backend", text="Backend development with Django and PostgreSQL at IndusCart.",
             relates_to="exp-induscart", tags=["backend", "Django"]),
        Fact(id="f-urdu-weights", text="Released the Urdu speech model weights under an open licence.",
             relates_to="proj-urdu-asr", tags=["open source"]),
    ]
    confirmations = [
        Confirmation(
            id="c-harbourline",
            question=(
                "Your notes mention Harbourline, but your CV has no Harbourline employment entry. Was Harbourline "
                "an employer? If so, please give your job title, start/end dates and employment type."
            ),
            why="Employment history is never invented; Harbourline will not appear as an employer until confirmed.",
            blocking=True,
        ),
        Confirmation(
            id="c-induscart-name",
            question="Your CV says 'IndusCart' but your notes say 'IndusCart Pvt Ltd'. Which is the company's official name?",
            why="Company names must match background checks. 'IndusCart' (CV) is used until you confirm.",
        ),
        Confirmation(
            id="c-citizenship",
            question=(
                "Which citizenship(s) do you hold, and do you currently have the right to work in any country other "
                "than your country of residence? (Used only to answer work-authorization questions truthfully.)"
            ),
            why="Work-authorization and sponsorship answers are legal declarations and are never guessed.",
            blocking=True,
        ),
        Confirmation(
            id="c-salary",
            question=(
                "What salary expectations should applications state? E.g. Germany/Netherlands relocation (EUR/yr), "
                "UK (GBP/yr), US/Canada (USD/CAD/yr), and international remote (USD/yr or /month)."
            ),
            why="Salary questions are answered only with figures you have approved.",
        ),
        Confirmation(
            id="c-notice",
            question="What is your notice period at your current employer, and your earliest realistic start date?",
            why="Common application question.",
        ),
    ]
    return ProfileData(
        cv=example_cv(),
        facts=facts,
        application_defaults=ApplicationDefaults(
            relocation_countries=["NL", "DE", "IE", "GB", "CA", "SE", "AE", "SG"],
        ),
        confirmations=confirmations,
        positioning={
            "objectives": [
                "Priority 1: a machine learning role abroad with visa sponsorship or a relocation package",
                "Priority 2: a remote machine learning role paid in USD, EUR or GBP",
            ],
            "interests": ["ML in production", "document AI", "forecasting", "data platforms"],
            "experience_years_statement": "7 years (CV).",
            "source": BRIEF,
        },
    )
