import html
from typing import Optional
import uuid
import streamlit as st
from core.exceptions import AIParserError, ConfigurationError, ValidationError
from core.models import DeploymentRecord, DeploymentStatus, InterpretedInfrastructure
from database.repository import DeploymentRepository
from services.ai_parser import AIInfrastructureParser
from ui.theme import icon, render_stepper, render_top_header, status_dot

PRESET_EXAMPLES = [
    "Create a private EC2 instance in Mumbai with t3.micro, 8 GB encrypted gp3 storage, using my existing VPC and subnet.",
    "Launch a public EC2 instance in Mumbai with t3.micro, 8 GB gp3 storage, public IP enabled, using my existing VPC and public subnet.",
    "Deploy a production EC2 instance with t3.micro, 8 GB encrypted gp3 storage, monitoring enabled, and tag Environment=Production.",
    "Create a secure S3 bucket named cloudchat-app-storage in ap-south-1 with server-side encryption enabled, block public access enabled, versioning enabled, and tags project=CloudChat, environment=demo, owner=cloudchat.",
]


def _format_chat_content(content: str) -> str:
    """Converts markdown formatting (e.g. **bold**, `code`, newlines) to clean HTML."""
    if not content:
        return ""
    try:
        import markdown
        html_out = markdown.markdown(content.strip())
        if html_out.startswith("<p>") and html_out.endswith("</p>") and html_out.count("<p>") == 1:
            html_out = html_out[3:-4]
        return html_out
    except Exception:
        import re
        formatted = re.sub(r'\*\*(.*?)\*\*', r'<strong>\1</strong>', content)
        formatted = re.sub(r'`(.*?)`', r'<code>\1</code>', formatted)
        formatted = formatted.replace('\n\n', '<br/><br/>').replace('\n', '<br/>')
        return formatted


def _get_or_init_chat_messages(repo: Optional[DeploymentRepository] = None):
    """Loads chat messages from SQLite or seeds the initial workspace prompt."""
    if repo is None:
        repo = DeploymentRepository()
    db_msgs = repo.list_chat_messages(limit=100)
    if not db_msgs:
        welcome_id = "msg-welcome-default"
        welcome_content = (
            "Describe the AWS infrastructure you want to provision, or choose a quick-start template "
            "below to generate a reviewable AWS deployment plan."
        )
        repo.add_chat_message(welcome_id, "assistant", welcome_content)
        return [{"message_id": welcome_id, "role": "assistant", "content": welcome_content}]

    seen_ids = set()
    deduped = []
    for msg in db_msgs:
        mid = msg.get("message_id")
        if mid and mid in seen_ids:
            continue
        if mid:
            seen_ids.add(mid)
        deduped.append(msg)
    return deduped


def process_chat_submission(
    user_input: str,
    submission_id: str,
    session_state: dict,
    repo: DeploymentRepository,
    parser: Optional[AIInfrastructureParser] = None,
) -> bool:
    """Processes a user chat submission idempotently using a unique submission_id."""
    clean_input = user_input.strip()
    if not clean_input:
        return False

    processed_ids = session_state.setdefault("processed_submission_ids", set())
    if submission_id in processed_ids:
        return False

    processed_ids.add(submission_id)
    session_state["last_processed_submission_id"] = submission_id
    session_state["user_chat_input"] = ""

    messages = session_state.setdefault("chat_messages", [])

    user_msg_id = f"user-{submission_id}"
    repo.add_chat_message(user_msg_id, "user", clean_input)
    messages.append({
        "message_id": user_msg_id,
        "role": "user",
        "content": clean_input,
    })

    if parser is None:
        parser = AIInfrastructureParser()

    interpreted: InterpretedInfrastructure = parser.parse(clean_input)
    session_state["active_interpreted_infra"] = interpreted

    dep_id = str(uuid.uuid4())
    record = DeploymentRecord(
        deployment_id=dep_id,
        user_request=clean_input,
        service=interpreted.service.value,
        status=DeploymentStatus.DRAFT,
        parsed_intent=interpreted.model_dump(),
        aws_region=interpreted.region,
    )
    repo.create(record)
    session_state["active_deployment_id"] = dep_id

    res = interpreted.resources[0] if interpreted.resources else None
    inst_type = res.instance_type if res else "t3.micro"
    response_text = (
        f"Interpreted target service **{interpreted.service.value.upper()}** "
        f"in **{interpreted.region}** with **{inst_type}**. "
        "Proceeding to structured infrastructure intent review."
    )

    ai_msg_id = f"ai-{submission_id}"
    repo.add_chat_message(ai_msg_id, "assistant", response_text, deployment_id=dep_id)
    messages.append({
        "message_id": ai_msg_id,
        "role": "assistant",
        "content": response_text,
    })

    return True


def render_chat_view():
    """Renders Page 1: New Deployment."""
    render_top_header("New Deployment")

    st.markdown(
        '<div style="color:var(--text-secondary); font-size:14px; margin-bottom:18px;">'
        'Describe your AWS infrastructure in plain English. Cloud-Chat translates your request into a '
        'structured specification, estimates cost, and builds a cryptographically verified Boto3 deployment plan.'
        '</div>',
        unsafe_allow_html=True,
    )

    # Five-stage workflow indicator: Intent -> Design -> Plan -> Deploy -> Verify
    render_stepper([
        ("Intent", "active"),
        ("Design", "pending"),
        ("Plan", "pending"),
        ("Deploy", "pending"),
        ("Verify", "pending"),
    ])

    if "chat_messages" not in st.session_state:
        st.session_state["chat_messages"] = _get_or_init_chat_messages()

    # Prominent Infrastructure Specification Composer
    st.markdown(
        f'<div class="cc-card-title" style="margin-bottom:10px;">'
        f'<span class="cc-card-title-left">{icon("terminal", size=16)} Infrastructure Specification</span>'
        f'<span class="cc-badge cc-badge-accent">Natural Language</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    preset_val = st.session_state.get("user_chat_input", "")
    with st.form("chat_form", clear_on_submit=True):
        user_input = st.text_area(
            "Describe the target AWS workload",
            value=preset_val,
            placeholder="e.g. Create a private EC2 instance in Mumbai with t3.micro, 8 GB encrypted gp3 storage, using my existing VPC and subnet.",
            height=130,
        )
        fcol1, fcol2 = st.columns([3.5, 1.5])
        with fcol1:
            st.caption("Include instance type, storage size, target region, and private or public networking.")
        with fcol2:
            submitted = st.form_submit_button("Send Request", type="primary", width="stretch")

    if submitted:
        clean_input = user_input.strip()
        if not clean_input:
            st.warning("Enter an infrastructure request before sending.")
            return

        if "pending_submission_id" not in st.session_state:
            st.session_state["pending_submission_id"] = str(uuid.uuid4())

        submission_id = st.session_state["pending_submission_id"]

        with st.spinner("Analyzing infrastructure intent..."):
            try:
                repo = DeploymentRepository()
                success = process_chat_submission(clean_input, submission_id, st.session_state, repo)
                if success:
                    st.session_state.pop("pending_submission_id", None)
                    st.session_state["current_page"] = "Infrastructure Intent"
                    st.rerun()
            except ConfigurationError as e:
                st.error(f"Configuration Error: {e}")
            except ValidationError as e:
                st.error(f"Validation Error: {e}")
            except AIParserError as e:
                st.error(f"AI Interpretation Error: {e}")
            except Exception as e:
                st.error(f"Unexpected Error: {e}")

    # Three visually distinct, single clickable quick-start template cards below composer
    st.markdown(
        '<div id="cc-templates-anchor" style="font-size:13px; font-weight:600; color:var(--text-primary); margin:20px 0 10px 2px;">'
        'Quick-start templates'
        '</div>',
        unsafe_allow_html=True,
    )
    templates = [
        ("Private EC2", "t3.micro · 8 GB encrypted gp3 · Private VPC subnet", "ex_1", 0),
        ("Public EC2", "t3.micro · 8 GB gp3 · Public IP & public subnet", "ex_2", 1),
        ("Production EC2", "t3.micro · Encrypted gp3 · Monitoring & Prod tags", "ex_3", 2),
        ("Secure S3 Bucket", "SSE-S3 · Block Public Access · Versioning & tags", "ex_4", 3),
    ]
    tcols = st.columns(4)
    for col, (title, desc, btn_key, idx) in zip(tcols, templates):
        with col:
            if st.button(f"**{title}**\n\n{desc}", key=btn_key, width="stretch"):
                st.session_state["user_chat_input"] = PRESET_EXAMPLES[idx]
                st.rerun()

    # Recent Conversation
    all_msgs = st.session_state.get("chat_messages", [])
    recent_msgs = all_msgs[-3:] if len(all_msgs) > 3 else all_msgs
    if recent_msgs:
        st.markdown(
            '<div style="height:1px; background:var(--glass-border); margin:24px 0 16px 0;"></div>'
            '<div style="font-size:13px; font-weight:600; color:var(--text-primary); margin-bottom:10px;">'
            'Recent conversation'
            '</div>',
            unsafe_allow_html=True,
        )
        for msg in recent_msgs:
            formatted_body = _format_chat_content(msg["content"])
            if msg["role"] == "user":
                st.markdown(
                    f'<div class="chat-user">'
                    f'<div class="cc-chat-meta">{status_dot("accent")}<span>You</span></div>'
                    f'<div style="font-size:14px; line-height:1.55;">{formatted_body}</div>'
                    f'</div>',
                    unsafe_allow_html=True,
                )
            else:
                st.markdown(
                    f'<div class="chat-ai">'
                    f'<div class="cc-chat-meta">{icon("terminal", size=13, color="var(--accent-secondary)")}<span>Cloud-Chat</span></div>'
                    f'<div style="font-size:14px; line-height:1.55;">{formatted_body}</div>'
                    f'</div>',
                    unsafe_allow_html=True,
                )
