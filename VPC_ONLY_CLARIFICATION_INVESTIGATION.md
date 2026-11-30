# Cloud-Chat V2 — VPC-Only Clarification Investigation (Read-Only)

**Working Directory**: `C:\Users\adity\Downloads\Cloud-Chat-V2-Copy`  
**Date**: 2026-11-28  
**Safety Flags**: `ENABLE_MOCK_MODE=False` · `ENABLE_REAL_BOTO3_DEPLOY=True` *(no files, `.env`, or AWS resources modified)*

---

## 1. Where the Clarification Message Is Generated

The exact message is generated in [services/ai_parser.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py#L295-L315) inside `AIInfrastructureParser._enforce_network_and_tag_rules()`:

```python
has_explicit_public = bool(re.search(r'\b(public|internet-facing|external)\b', prompt_lower))
has_explicit_private = bool(re.search(r'\b(private|internal|isolated)\b', prompt_lower))
...
elif has_explicit_public and has_explicit_private:
    model.requires_clarification = True
    if "Networking deployment mode selection required (PUBLIC or PRIVATE)" not in model.missing_information:
        model.missing_information.append("Networking deployment mode selection required (PUBLIC or PRIVATE)")
    if not model.clarification_question:
        model.clarification_question = (
            "Your request mentioned both public and private networking. "
            "Please clarify: should this EC2 instance be deployed in a PUBLIC subnet (internet-facing) or a PRIVATE subnet (internal/isolated)?"
        )
```

---

## 2. Why an EC2-Specific Clarification Fires on a VPC-Only Specification

`AIInfrastructureParser.parse()` ([services/ai_parser.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py#L232-L234)) calls `self._enforce_network_and_tag_rules(interpreted, clean_prompt)` **unconditionally**, even when `interpreted.resources` is empty (`[]`) and `interpreted.service_specs` contains only a `vpc` item.

Because a VPC-only request with one public subnet and one private subnet contains both `"public"` and `"private"`, `has_explicit_public` and `has_explicit_private` both evaluate to `True`. `_enforce_network_and_tag_rules()` does not check `if not model.resources:`, so it forces `requires_clarification = True` and sets the EC2-instance clarification question.

---

## 3. Conversation / Request Contamination Check

**No chat-history contamination occurs in parsing.**  
In [ui/chat_view.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/ui/chat_view.py#L95), `parser.parse(clean_input)` receives only the single current `clean_input` string, and `_call_groq()` / `_call_gemini()` ([services/ai_parser.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py#L411-L462)) send only `SYSTEM_PROMPT` plus that single prompt. The issue is deterministic post-processing in `_enforce_network_and_tag_rules()`.

---

## 4. Is the Normalized VPC Spec Being Interpreted as EC2?

In [services/infrastructure_planner.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/infrastructure_planner.py#L83-L84), `InfrastructurePlanner.plan()` checks `if interpreted.service_specs: return self._plan_multi_service(...)`, so a VPC `service_specs` item **is** routed to the multi-service VPC planner rather than EC2.

However, `_plan_multi_service()` ([services/infrastructure_planner.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/infrastructure_planner.py#L385)) computes readiness as:
`PlannerReadinessStatus.NEEDS_USER_INPUT if (interpreted.requires_clarification or missing_info) else PlannerReadinessStatus.READY`.
Because `_enforce_network_and_tag_rules()` already set `interpreted.requires_clarification = True` and appended `"Networking deployment mode selection required (PUBLIC or PRIVATE)"`, `_plan_multi_service()` is blocked in `NEEDS_USER_INPUT`.

---

## 5. Why Requested Resource Names Change (`cc-stage1-vpc` -> `my-vpc`)

In [services/ai_parser.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py#L72-L107), `SYSTEM_PROMPT` defines `vpc: {"name", ...}` without any rule requiring the LLM to preserve user-specified resource or subnet names verbatim, and `_enforce_multi_service_rules()` does not extract or preserve explicit names from the prompt. As a result, the LLM substitutes generic names like `"my-vpc"` (or `VPCSpec` defaults to `"app-vpc"` in [core/models.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/core/models.py#L209) if omitted).

---

## 6. Recommended Smallest Targeted Fix

1. **Guard `_enforce_network_and_tag_rules()` in [services/ai_parser.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py#L275)**:
   - Return early when no EC2 instances are being provisioned (`if not model.resources: return`), so a VPC-only `service_specs` request with both public and private subnets never triggers EC2 placement clarification.
2. **Preserve Explicit Resource Names in `SYSTEM_PROMPT` ([services/ai_parser.py](file:///C:/Users/adity/Downloads/Cloud-Chat-V2-Copy/services/ai_parser.py#L78-L87))**:
   - Add an explicit rule instructing the model to copy user-provided resource and subnet names verbatim (e.g., `cc-stage1-vpc`, `cc-stage1-private-a`, `cc-stage1-public-b`) instead of substituting generic names like `my-vpc`.

---

## Safety Confirmation

- No source files, `.env`, configuration, IAM policies, AWS credentials, or AWS resources were modified.
- No AWS API calls or deployments were executed, and `Cloud-Chat-V2` was not touched.
