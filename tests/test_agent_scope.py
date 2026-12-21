from agent_scope import narrow_agents, scope_note

ALL = ["flight_agent", "hotel_agent", "weather_agent", "budget_agent", "itinerary_agent"]


def test_weather_only_prompt_is_narrowed():
    q = "What is the weather like in Lisbon in March, and what should I pack?"
    assert narrow_agents(q, ALL) == ["weather_agent", "itinerary_agent"]


def test_flights_only_prompt_is_narrowed():
    q = "Find the best flight options from Washington DC (IAD) to London next month, with fares and timings."
    assert narrow_agents(q, ALL) == ["flight_agent", "itinerary_agent"]


def test_two_topics_are_kept_in_order():
    assert narrow_agents("Which hotels and flights for Rome?", ALL) == ["flight_agent", "hotel_agent", "itinerary_agent"]


def test_full_trip_requests_are_left_alone():
    for q in ["Plan a complete 7 days Japan trip from Washington DC including flights, hotels, weather and sightseeing under 5K.",
              "Plan a 4 day London trip for next month including flights, hotels, weather and a day-wise itinerary.",
              "Plan a 6 day Thailand trip with beaches and city sightseeing, including flights and hotels, under 5K."]:
        assert narrow_agents(q, ALL) == ALL


def test_unrecognised_request_keeps_supervisor_choice():
    assert narrow_agents("Is Iceland worth visiting?", ["weather_agent", "itinerary_agent"]) == ["weather_agent", "itinerary_agent"]


def test_scope_note_only_for_narrow_requests():
    full = "Plan a complete 7 days Japan trip including flights and hotels."
    assert scope_note(full, ALL) == ""
    assert scope_note(full, ["flight_agent", "hotel_agent", "itinerary_agent"]) == ""      # trip plan: never scoped down
    note = scope_note("What is the weather in Lisbon in March?", ["weather_agent", "itinerary_agent"])
    assert note.startswith("SCOPE: the user asked only about weather and packing")
    assert scope_note("weather in Lisbon", []) == ""
