"""Nigeria's 36 states, the FCT and their 774 local government areas.

One static file (``data/ng_states_lgas.json``), from INEC's list. The City
picker offers the state's LGAs, then "Other" for a town typed in words, so a
school in Effurun can pick Uvwie or type Effurun. Nothing here is guessed: a
town that is not an LGA is written by the school.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from django import forms

DATA = Path(__file__).resolve().parent / "data" / "ng_states_lgas.json"
OTHER = "__other__"


@lru_cache(maxsize=1)
def states() -> dict[str, list[str]]:
    """{state: [lga, ...]} in the file's order (alphabetical, FCT among them)."""
    data = json.loads(DATA.read_text(encoding="utf-8"))
    return {row["state"]: row["lgas"] for row in data["states"]}


def state_label(state: str) -> str:
    return "FCT (Abuja)" if state == "FCT" else state


def place_text(city: str, state: str) -> str:
    """"Uvwie, Delta State", "Bwari, FCT". The one way a place is written out."""
    if not state:
        return city
    where = "FCT" if state == "FCT" else f"{state} State"
    return f"{city}, {where}" if city else where


class StateCityMixin(forms.Form):
    """Two pickers: State, then City (disabled until a state is chosen, "Other"
    last). ``cleaned_data`` gets ``state`` and ``city`` as plain words.

    Without script the City list shows every state's LGAs grouped by state; the
    script in ``sc.js`` narrows it to the state picked.
    """

    state = forms.ChoiceField(label="State")
    city = forms.ChoiceField(label="City or local government")
    city_other = forms.CharField(
        label="Town", max_length=80, required=False,
        widget=forms.TextInput(attrs={"placeholder": "Type your town", "autocomplete": "address-level2"}),
    )

    def setup_state_city(self, required: bool = True):
        table = states()
        self.fields["state"].choices = [("", "Choose your state")] + [(s, state_label(s)) for s in table]
        self.fields["city"].choices = (
            [("", "Choose your city")]
            + [(state_label(s), [(f"{s}|{lga}", lga) for lga in lgas]) for s, lgas in table.items()]
            + [(OTHER, "Other")]
        )
        self.fields["state"].required = required
        self.fields["city"].required = required
        self.fields["state"].widget.attrs.update({"data-state-picker": ""})
        self.fields["city"].widget.attrs.update({"data-city-picker": ""})
        self.fields["city_other"].widget.attrs.update({"data-city-other": ""})

    def clean_state_city(self, data: dict) -> dict:
        state, city = data.get("state") or "", data.get("city") or ""
        if city == OTHER:
            town = " ".join((data.get("city_other") or "").split())
            if not town:
                self.add_error("city_other", "Type your town.")
            data["city"] = town
        elif city:
            picked_state, _, lga = city.partition("|")
            if state and picked_state != state:
                self.add_error("city", f"Choose a city in {state_label(state)}.")
            data["city"] = lga
        return data
