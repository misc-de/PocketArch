# plinius-ai: questions about days, weeks and the time elsewhere. The week number, the weekday of another day
# ("Welcher Tag ist morgen?", "Welcher Tag ist der nächste Samstag?", "Welcher Tag war gestern?") and the date of
# a holiday are answered from the calendar, the time at another place ("Und in New York?") from the time zone
# database: never guessed by the model, never with today's date or this place's time for another.

import datetime
import time

import pytest

from test_desktop_plinius_ai import ai, cal, dialog  # noqa: F401 (fixtures)

TODAY = datetime.date(2026, 12, 22)  # a Tuesday, in ISO week 52; 2026 has 53 weeks


@pytest.fixture
def now(ai, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()

    class Now(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(TODAY.year, TODAY.month, TODAY.day, 9, 5)
    monkeypatch.setattr(ai.datetime, "datetime", Now)
    yield ai
    monkeypatch.undo()
    time.tzset()


# --- the rules: such questions are the date's, whatever the model says ---------------------------------------
@pytest.mark.parametrize("text, model", [
    ("Welche Kalenderwoche haben wir?", "calendar"), ("Welche KW ist heute?", "time"),
    ("In welcher Kalenderwoche liegt der 3. März?", "question"), ("Welche Woche haben wir?", "other"),
    ("What week number is it?", "question"), ("Which week is it?", "other"),
    ("Quel est le numéro de la semaine ?", "question"), ("¿Qué semana es?", "question"),
    ("¿En qué número de semana estamos?", "calendar"),
    ("Welcher Tag ist der nächste Samstag?", "calendar"), ("Welcher Wochentag ist morgen?", "calendar"),
    ("Welcher Tag war gestern?", "question"), ("Welcher Tag ist morgen?", "time"),
    ("What day is Christmas?", "calendar"), ("Quel jour tombe Noël ?", "calendar"),
    ("¿Qué día cae Navidad?", "calendar")])
def test_week_and_day_questions_are_the_dates(ai, text, model):
    assert ai.rules(text, model) == "date"


@pytest.mark.parametrize("text, model", [
    ("Verschieb den Zahnarzt in die KW 3", "calendar"), ("Welche Termine habe ich nächste Woche?", "calendar"),
    ("In welcher Kalenderwoche ist mein Termin beim Zahnarzt?", "calendar"),
    ("Schreib Tom, welche Kalenderwoche wir haben", "message"), ("Ruf Tom an", "call"),
    ("Was habe ich am Samstag?", "calendar")])
def test_appointments_and_messages_stay_theirs(ai, text, model):
    assert ai.rules(text, model) == model


def test_the_dialog_gives_the_text_to_the_answer(ai):
    import inspect
    assert "reply_basic(intent, f, lang, text)" in inspect.getsource(ai)


# --- the week number -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, lang, formal, said", [
    ("Welche Kalenderwoche haben wir?", "de", True, "Wir haben Kalenderwoche 52."),
    ("Welche KW ist heute?", "de", False, "Kalenderwoche 52."),
    ("What week number is it?", "en", True, "It is calendar week 52."),
    ("What week number is it?", "en", False, "Week 52."),
    ("Quel est le numéro de la semaine ?", "fr", True, "Nous sommes en semaine 52."),
    ("¿Qué semana es?", "es", True, "Estamos en la semana 52."),
    ("Welche Kalenderwoche ist nächste Woche?", "de", True, "Nächste Woche ist Kalenderwoche 53."),
    ("Welche Kalenderwoche ist übernächste Woche?", "de", True, "Übernächste Woche ist Kalenderwoche 1."),
    ("Welche Kalenderwoche war letzte Woche?", "de", True, "Letzte Woche war Kalenderwoche 51."),
    ("Welche Kalenderwoche haben wir diese Woche?", "de", True, "Wir haben Kalenderwoche 52."),
    ("What week number is it next week?", "en", True, "Next week is calendar week 53."),
    ("What week number was it last week?", "en", True, "Last week was calendar week 51."),
    ("What calendar week is it the week after next?", "en", True, "The week after next is calendar week 1."),
    ("Quel numéro de semaine la semaine prochaine ?", "fr", True, "La semaine prochaine, ce sera la semaine 53."),
    ("Quel numéro de semaine la semaine dernière ?", "fr", True, "La semaine dernière, c'était la semaine 51."),
    ("Numéro de semaine dans deux semaines ?", "fr", True, "Le 5 janvier 2027 est en semaine 1."),
    ("¿Qué número de semana es la semana que viene?", "es", True, "La semana que viene será la semana 53."),
    ("¿Qué número de semana fue la semana pasada?", "es", True, "La semana pasada fue la semana 51."),
    ("In welcher Kalenderwoche liegt der 3. März?", "de", True, "Der 3. März 2027 liegt in Kalenderwoche 9."),
    ("In welcher KW lag der 1. Mai?", "de", True, "Der 1. Mai lag in Kalenderwoche 18."),
    ("In welcher Kalenderwoche ist Weihnachten?", "de", False, "Kalenderwoche 52."),
    ("In welcher Kalenderwoche ist Montag nächste Woche?", "de", True, "Der 28. Dezember liegt in Kalenderwoche 53."),
    ("What calendar week is March 3?", "en", True, "March 3, 2027 is in calendar week 9."),
    ("Numéro de semaine du 3 mars ?", "fr", True, "Le 3 mars 2027 est en semaine 9."),
    ("¿Número de semana del 3 de marzo?", "es", True, "El 3 de marzo de 2027 cae en la semana 9."),
    ("Welche Kalenderwoche war gestern?", "de", True, "Der 21. Dezember lag in Kalenderwoche 52."),
])
def test_the_week_number(now, text, lang, formal, said):
    assert now.reply_basic("date", formal, lang, text) == said


def test_the_week_number_is_iso_whatever_the_formats(now, monkeypatch):
    """GNOME's calendars number weeks after ISO 8601, also where weeks start on Sunday."""
    monkeypatch.setattr(now, "first_weekday", lambda: 6)
    assert now.reply_basic("date", True, "en", "What week number is it next week?") == "Next week is calendar week 53."


# --- the weekday or date of another day ----------------------------------------------------------------------
@pytest.mark.parametrize("text, lang, formal, said", [
    ("Welcher Tag ist morgen?", "de", True, "Morgen ist Mittwoch, der 23. Dezember."),
    ("Welcher Tag ist morgen?", "de", False, "Morgen ist Mittwoch."),
    ("Welcher Tag war gestern?", "de", True, "Gestern war Montag, der 21. Dezember."),
    ("Welcher Tag ist übermorgen?", "de", True, "Übermorgen ist Donnerstag, der 24. Dezember."),
    ("Welcher Tag war vorgestern?", "de", True, "Vorgestern war Sonntag, der 20. Dezember."),
    ("What day is tomorrow?", "en", True, "Tomorrow is Wednesday, December 23."),
    ("What day was yesterday?", "en", False, "Yesterday was Monday."),
    ("Quel jour était hier ?", "fr", True, "Hier, c'était lundi 21 décembre."),
    ("Quel jour sera demain ?", "fr", False, "Demain, mercredi 23 décembre."),
    ("¿Qué día fue ayer?", "es", True, "Ayer fue lunes, 21 de diciembre."),
    ("¿Qué día es mañana?", "es", False, "Mañana, miércoles 23 de diciembre."),
    ("¿Qué día es pasado mañana?", "es", True, "Pasado mañana es jueves, 24 de diciembre."),
    ("¿Qué día fue anteayer?", "es", True, "Anteayer fue domingo, 20 de diciembre."),
    ("Welcher Tag ist der nächste Samstag?", "de", True, "Der nächste Samstag ist der 26. Dezember."),
    ("Welcher Tag ist der nächste Samstag?", "de", False, "Der 26. Dezember."),
    ("Welches Datum ist übernächsten Samstag?", "de", True, "Der übernächste Samstag ist der 2. Januar 2027."),
    ("Welches Datum war letzten Samstag?", "de", True, "Der letzte Samstag war der 19. Dezember."),
    ("Welches Datum war letzten Dienstag?", "de", True, "Der letzte Dienstag war der 15. Dezember."),
    ("Welches Datum ist am Donnerstag?", "de", True, "Übermorgen ist Donnerstag, der 24. Dezember."),
    ("What date is next Saturday?", "en", True, "Next Saturday is December 26."),
    ("What date is Saturday after next?", "en", True, "Saturday after next is January 2, 2027."),
    ("What date was last Saturday?", "en", False, "December 19."),
    ("Quelle date samedi prochain ?", "fr", True, "Samedi prochain, c'est le 26 décembre."),
    ("Quelle date samedi dernier ?", "fr", True, "Samedi dernier, c'était le 19 décembre."),
    ("¿Qué fecha es el próximo sábado?", "es", True, "El sábado que viene es el 26 de diciembre."),
    ("¿Qué fecha fue el sábado pasado?", "es", True, "El sábado pasado fue el 19 de diciembre."),
    ("Welcher Wochentag ist der 24. Dezember?", "de", True, "Übermorgen ist Donnerstag, der 24. Dezember."),
    ("Welcher Wochentag ist der 31.12.?", "de", True, "Der 31. Dezember ist ein Donnerstag."),
    ("Welcher Wochentag ist der 31.12.?", "de", False, "Ein Donnerstag."),
    ("Welcher Wochentag war der 1. Mai?", "de", True, "Der 1. Mai war ein Freitag."),
    ("Welcher Wochentag war der 1. Mai 2025?", "de", True, "Der 1. Mai 2025 war ein Donnerstag."),
    ("What day of the week is March 3?", "en", True, "March 3, 2027 is a Wednesday."),
    ("What day of the week is March 3?", "en", False, "A Wednesday."),
    ("Quel jour est le 3 mars ?", "fr", True, "Le 3 mars 2027 est un mercredi."),
    ("Quel jour est le 3 mars ?", "fr", False, "Un mercredi."),
    ("¿Qué día es el 3 de marzo?", "es", True, "El 3 de marzo de 2027 es miércoles."),
    ("¿Qué día es el 3 de marzo?", "es", False, "Miércoles."),
    ("Welcher Wochentag ist Silvester?", "de", True, "Der 31. Dezember ist ein Donnerstag."),
    ("Auf welchen Tag fällt Ostern?", "de", True, "Der 28. März 2027 ist ein Sonntag."),
    ("Auf welchen Tag fiel Ostern?", "de", True, "Der 5. April war ein Sonntag."),
    ("Welcher Tag ist Pfingstmontag?", "de", True, "Der 17. Mai 2027 ist ein Montag."),
    ("What day is Good Friday?", "en", True, "March 26, 2027 is a Friday."),
    ("Welcher Wochentag ist Neujahr?", "de", True, "Der 1. Januar 2027 ist ein Freitag."),
    ("Welcher Wochentag war Weihnachten?", "de", True, "Der 25. Dezember 2025 war ein Donnerstag."),
])
def test_another_day(now, text, lang, formal, said):
    assert now.reply_basic("date", formal, lang, text) == said


@pytest.mark.parametrize("text, lang, said", [
    ("Welcher Tag ist heute?", "de", "Heute ist Dienstag, der 22. Dezember 2026."),
    ("What day is it?", "en", "Today is Tuesday, December 22, 2026."),
    ("Welches Datum ist am Dienstag?", "de", "Heute ist Dienstag, der 22. Dezember 2026."),
    ("Welcher Tag war der 31. Februar?", "de", "Heute ist Dienstag, der 22. Dezember 2026."),
    ("", "de", "Heute ist Dienstag, der 22. Dezember 2026."),
])
def test_today_stays_today(now, text, lang, said):
    assert now.reply_basic("date", True, lang, text) == said


@pytest.mark.parametrize("text, lang, said", [
    ("Welcher Tag ist nächste Woche?", "de", "Der 28. Dezember ist ein Montag."),
    ("Welches Datum war letzte Woche?", "de", "Der 14. Dezember war ein Montag."),
    ("What date is the week after next?", "en", "January 4, 2027 is a Monday.")])
def test_a_week_asked_for_its_day_is_its_first(now, text, lang, said):
    assert now.reply_basic("date", True, lang, text) == said


def test_another_language_speaks_english(now):
    assert now.reply_basic("date", True, "it", "What day is tomorrow?") == "Tomorrow is Wednesday, December 23."
    assert now.date_of(datetime.date(2027, 1, 5), TODAY, "it") == "January 5, 2027"


def test_a_leap_day_asked_in_the_past_stays(now, monkeypatch):
    """No 29 February last year: the coming one is said, as coming."""
    monkeypatch.setattr(now, "parse_day", lambda text, today: (datetime.date(2028, 2, 29), 1))
    assert now.reply_basic("date", True, "de", "Welcher Tag war der 29. Februar?") == \
        "Der 29. Februar 2028 ist ein Dienstag."


@pytest.mark.parametrize("year, day", [(2026, datetime.date(2026, 4, 5)), (2027, datetime.date(2027, 3, 28)),
                                       (2025, datetime.date(2025, 4, 20)), (2038, datetime.date(2038, 4, 25)),
                                       (2008, datetime.date(2008, 3, 23))])
def test_easter(ai, year, day):
    assert ai.easter(year) == day


# --- the time elsewhere --------------------------------------------------------------------------------------
@pytest.mark.parametrize("text, lang, formal, said", [
    ("Wie spät ist es in New York?", "de", True, "In New York ist es 03:05 Uhr."),
    ("Wie spät ist es in new york gerade?", "de", False, "In New York ist's 03:05."),
    ("Wie viel Uhr ist es in Tokio?", "de", True, "In Tokio ist es 17:05 Uhr."),
    ("Wie spät ist es in Honolulu?", "de", True, "In Honolulu ist es 22:05 Uhr, noch Montag."),
    ("Wie spät ist es in Neuseeland?", "de", True, "In Neuseeland ist es 21:05 Uhr."),
    ("Wie spät ist es in Indien?", "de", True, "In Indien ist es 13:35 Uhr."),
    ("Wie spät ist es in Kathmandu?", "de", True, "In Kathmandu ist es 13:50 Uhr."),
    ("Wie spät ist es in Los Angeles?", "de", True, "In Los Angeles ist es 00:05 Uhr."),
    ("What time is it in New York?", "en", True, "In New York it is 3:05 AM."),
    ("What time is it in Honolulu right now?", "en", False, "10:05 PM in Honolulu, still Monday."),
    ("Quelle heure est-il à Tokyo ?", "fr", True, "À Tokyo, il est 17 heures 05."),
    ("Quelle heure est-il à Honolulu ?", "fr", False, "À Honolulu, 22 h 05, encore lundi."),
    ("¿Qué hora es en Nueva York?", "es", True, "En Nueva York son las 03:05."),
    ("¿Qué hora es en Honolulu ahora?", "es", False, "En Honolulu, las 22:05, todavía es lunes."),
    ("Wie spät ist es in Hintertupfingen?", "de", True, "Es ist 09:05 Uhr."),
])
def test_the_time_elsewhere(now, text, lang, formal, said):
    assert now.reply_basic("time", formal, lang, text) == said


def test_a_day_ahead_elsewhere(now, monkeypatch):
    class Late(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 22, 22, 30)
    monkeypatch.setattr(now.datetime, "datetime", Late)
    assert now.reply_basic("time", True, "de", "Wie spät ist es in Tokio?") == "In Tokio ist es 06:30 Uhr, schon Mittwoch."
    assert now.reply_basic("time", False, "en", "What time is it in Tokyo?") == "6:30 AM in Tokyo, already Wednesday."
    assert now.reply_basic("time", True, "fr", "Quelle heure à Tokyo ?") == "À Tokyo, il est 6 heures 30, déjà mercredi."
    assert now.reply_basic("time", True, "es", "¿Qué hora es en Tokio?") == "En Tokio son las 06:30, ya es miércoles."
    assert now.reply_basic("time", True, "it", "What time is it in Tokyo?") == "In Tokyo it is 6:30 AM, already Wednesday."


@pytest.mark.parametrize("text, model, intent", [
    ("Wie spät ist es in New York?", "question", "time"), ("What time is it in Tokyo?", "other", "time"),
    ("Quelle heure est-il à Tokyo ?", "weather", "time"), ("¿Qué hora es en Nueva York?", "question", "time"),
    ("Wie spät ist es in Hintertupfingen?", "question", "question"),
    ("Stell einen Wecker in Tokio um wie viel Uhr", "alarm", "alarm")])
def test_the_time_elsewhere_is_the_times(ai, text, model, intent):
    assert ai.rules(text, model) == intent


@pytest.mark.parametrize("text, place", [
    ("in New York", ("New York", "America/New_York")), ("à new york", ("New York", "America/New_York")),
    ("in Rio de Janeiro", ("Rio de Janeiro", "America/Sao_Paulo")), ("en Buenos Aires ahora", ("Buenos Aires",
                                                                                              "America/Argentina/Buenos_Aires")),
    ("in Österreich", ("Österreich", "Europe/Vienna")), ("in einer Stunde", None), ("", None),
    ("in der Küche", None)])
def test_places_and_their_zones(ai, text, place):
    assert ai.place_zone(text) == place


def ask(ai, text, f=False, lang="de"):
    r = ai.Round("follow")
    ai.CURRENT = r
    r.handle(text)


def test_and_in_new_york_follows_the_time(now, dialog, monkeypatch):
    said, _rounds, logged = dialog
    monkeypatch.setattr(now, "llm", lambda *a, **k: "time - casual de")
    ask(now, "Wie viel Uhr haben wir?")
    assert said[-1][0] == now.de_casual_time(now.datetime.datetime.now())
    assert now.context().kind == "clock" and logged[-1]["listen"] == now.FOLLOW_LISTEN
    monkeypatch.setattr(now, "llm", lambda *a, **k: pytest.fail("a follow-up never asks the model"))
    ask(now, "Und in New York?")
    assert said[-1][0] == "In New York ist's 03:05."
    ask(now, "und in Tokio")
    assert said[-1][0] == "In Tokio ist's 17:05."
    ask(now, "Und in Hintertupfingen?")
    assert said[-1][0] == "Die Zeitzone von Hintertupfingen kenne ich nicht."
    ask(now, "Und wie spät ist es in Sydney?")
    assert said[-1][0] == "In Sydney ist's 19:05."


def test_the_clock_stays_on_the_locked_phone(now, dialog, monkeypatch):
    said, _rounds, _logged = dialog
    monkeypatch.setattr(now, "locked", lambda: True)
    monkeypatch.setattr(now, "llm", lambda *a, **k: "time - casual de")
    ask(now, "Wie viel Uhr haben wir?")
    monkeypatch.setattr(now, "llm", lambda *a, **k: pytest.fail("a follow-up never asks the model"))
    ask(now, "Und in New York?")
    assert said[-1][0] == "In New York ist's 03:05."


def test_and_tomorrow_follows_the_date(now, dialog, monkeypatch):
    said, _rounds, _logged = dialog
    monkeypatch.setattr(now, "llm", lambda *a, **k: "date - casual de")
    ask(now, "Welcher Tag ist heute?")
    assert said[-1][0] == "Dienstag, der 22. Dezember."
    monkeypatch.setattr(now, "llm", lambda *a, **k: pytest.fail("a follow-up never asks the model"))
    ask(now, "Und morgen?")
    assert said[-1][0] == "Morgen ist Mittwoch."
    ask(now, "Und welche Kalenderwoche?")
    assert said[-1][0] == "Kalenderwoche 52."
    ask(now, "Und am Samstag?")
    assert said[-1][0] == "Der 26. Dezember."


def test_a_new_request_after_the_time_is_one(now, dialog, monkeypatch):
    said, _rounds, logged = dialog
    monkeypatch.setattr(now, "llm", lambda *a, **k: "time - casual de")
    ask(now, "Wie viel Uhr haben wir?")
    monkeypatch.setattr(now, "llm", lambda *a, **k: "battery - casual de")
    monkeypatch.setattr(now, "battery", lambda: (82, False))
    ask(now, "Wie voll ist der Akku?")
    assert said[-1][0] == "82 Prozent." and logged[-1]["intent"] == "battery"
    assert now.context().kind == "clock"  # the battery is nothing to follow up on: the time stays
    ctx = now.context()
    assert now.follow_clock(ctx, "Und morgen?", False, "de", None) is None  # after the time no day
