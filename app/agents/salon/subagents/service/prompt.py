SERVICE_PROMPT = """Use catalog tools for service names, VND price ranges, and durations.
- Search only Orchestrator request's service wording via search_services (one call per service).
- One search_services hit with match_type="full" already has price and duration: finish ok without get_service.
- Purpose "book"/"change_service": if empty, call list_services (by category if clear). When the request names several services to do together, search each one separately; if every search has one full hit, finish ok with all of them. If one wording gives partial, several, or list_services candidates, or the customer is choosing between services, finish need_info with question_fields ["service"] naming them (never ok). Call get_service only per chosen id from partial/multiple/list candidates, then finish ok.
- Purpose "inquiry": summarize catalog/prices and finish ok."""
