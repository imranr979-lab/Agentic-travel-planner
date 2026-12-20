"""Keep narrow requests narrow ("weather only", "flights only"): pure functions, no database or model needed."""
import re

AGENT_ORDER = ["flight_agent", "hotel_agent", "weather_agent", "budget_agent", "itinerary_agent"]

# Words that mean the user wants a whole trip plan: then the supervisor's own selection stands.
_FULL_PLAN = re.compile(r"\b(plan|planning|itinerar\w*|trip|vacation|holiday|day-?wise|days?|week|weekend|getaway|tour)\b", re.I)
_TOPICS = {
    "flight_agent": re.compile(r"\b(flights?|fly|flying|airfares?|airlines?|airports?|fares?|tickets?)\b", re.I),
    "hotel_agent": re.compile(r"\b(hotels?|hostels?|accommodations?|lodging|airbnb|where to stay|places? to stay)\b", re.I),
    "weather_agent": re.compile(r"\b(weather|climate|forecast|temperatures?|rain|snow|pack|packing)\b", re.I),
    "budget_agent": re.compile(r"\b(budget|costs?|prices?|afford\w*|cheap\w*|how much)\b", re.I),
}
_LABEL = {"flight_agent": "flights", "hotel_agent": "hotels", "weather_agent": "weather and packing", "budget_agent": "costs and budget"}


def narrow_agents(query: str, selected: list[str]) -> list[str]:
    """For a request that names only some topics and is not a full trip plan, run only those specialists."""
    if _FULL_PLAN.search(query or ""):
        return selected
    topics = [a for a in AGENT_ORDER[:-1] if _TOPICS[a].search(query or "")]
    if not topics:
        return selected
    return topics + ["itinerary_agent"]


def scope_note(query: str, selected: list[str]) -> str:
    """Prompt text that stops the writer from padding a narrow answer into a full trip plan. Empty for full plans."""
    specialists = [a for a in selected if a in _LABEL]
    if not specialists or _FULL_PLAN.search(query or ""):
        return ""
    topics = ", ".join(_LABEL[a] for a in specialists)
    return ("SCOPE: the user asked only about " + topics + ". Answer only that, in a short and focused response. "
            "Do not write a day-by-day itinerary and do not add sections or figures for topics that were not requested "
            "(no hotels, flights, budget or daily plan unless listed here). "
            "Where this conflicts with any section list below, follow this scope.")
