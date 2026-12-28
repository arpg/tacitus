#!/usr/bin/env python3
"""The calendar invite a confirming reply leaves to send, offered on the
reply's Send card once the reply goes out.

A reply that agrees a meeting time leaves one step: the invite. The owner
used to type it ("send an invite") right after the confirming reply went.
Now, when the reply goes out (the Send button, or a send from Outlook that
settles its card), the settled card offers it: one button, Send an invite.
A tap stages the event for the Create card, which the bot posts as it
posts any staged invite; nothing is created before the owner taps Create.

Code alone decides, with no model, from the thread as the owner's own read
gives it (get-conversation, run by the bot) and the reply's own words:

  took    their latest message offers times, and the reply takes exactly
          one of them: a time it names with its day, or a day or a clock
          that only one of their times has, in a sentence that says yes
          ("works", "see you"); with one time offered, a yes that names
          no time takes it. One rule reads a day, a date and a clock alone
          (_takes): a clause takes nothing when it says no, asks, sets a
          condition, is a maybe, names a clock on their zone, or likes
          another time better. A weekday means the offered times on it,
          however far ahead, never with "next".
  agreed  their latest message takes a time the owner offered
          (sched_thread_state.analyze: an acceptance needs his own offer),
          and the reply names that time or no time, and no sentence of it
          says a time does not work. When they took a window, the reply
          can name the start inside it, and must when they limited it
          ("after 2:30 PM") (_agreed).
  settled their latest message names a time the owner offered with a
          doubt ("works if we can use Zoom"), and the reply names it with
          a yes, or says a plain yes to a condition, a maybe or a part of
          the day; never a plain yes to a no, a question or a time on
          their clock, nor a yes without the clock when their answer gives
          another hour too (_settles).
  set     their latest message offers no time (or none came from them),
          and the reply sets one: its own words name exactly one dated
          time, in a sentence that is no question and sets it ("let's",
          "see you then", "is confirmed"), or the reply says the owner
          sends the invite. A "works" or a "great" beside a time the reply
          only mentions is not enough.

The remote record of the thread (mail_privacy.thread_brief), when there is
one, adds their offered times or their acceptance where the code reading
of the text found none; an acceptance still needs the owner's offer. The
thread is read only for a reply whose own words name a dated time, or a
day and a clock, or whose record says their message offers or takes a
time (worth_reading).

Not offered (`why`): a reply that names several of their times, a time
they did not offer, or hedges ("probably", "instead"); a reply that asks
them for the invite ("send me an invite"); a thread whose latest message
from them says they send it ("I'll send a calendar invite"); a time that
has passed; nobody left to invite; an event at that time that is this
meeting, on any calendar of the owner's (one of the invitees is on it,
or, on the main calendar, its title is the subject or names one of them;
never an EA hold, which is the slot kept for the meeting and gives way to
the invite on Create, offer_holds); an invite for
that thread and time already staged (the acceptance step, sched_acceptance,
a Create card that waits, or another offer).

The event (plan):
  subject     the reply's subject without Re:/Fwd: (sched_acceptance.subject_line)
  start, end  the time taken; the end the reply or their offer names, cut
              to the length either states when the offer is a longer window;
              else that length; else preferred_duration_minutes; else 30
  attendees   the reply's To line: never the owner, nobody only CC'd, no
              no-reply address (skills/scheduling-rules.md, who is invited)
  online      true unless the reply asks for a phone call or either says in
              person (sched_acceptance.meeting_mode)
  conversation_id, timezone, source "invite-offer"

The card (card()): the send's own status line first, then one line naming
the invite, and one button. Its value names the draft alone, never a ledger
row or a conversation (the web chat's Mark done closes what a thread's card
values name). The card waits for the tap; sweep() takes the button away
when the time passes, when the click window ends, or when the meeting shows
up on the calendar.

Store: invite-offers.json in the owner-private directory, by draft id: the
event, where the card is, the send's status line and the state (offered,
staging, staged, retired, with why). Owner processes only (the bot).

CLI (as the owner):
    invite_offer.py report     the offers by state, counts only
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

# One module under either name, so the bot's import and a plain one share
# the same functions and store.
sys.modules.setdefault("invite_offer", sys.modules[__name__])
sys.modules.setdefault("preprocessor.invite_offer", sys.modules[__name__])

SOURCE = "invite-offer"
STORE_NAME = "invite-offers.json"
KIND = "invite_offer"
ACTION = "send_invite"
LABEL = ":calendar: Send an invite"
# The card's buttons act this long after the offer (the bot's click window,
# MAX_CONFIRM_AGE_HOURS); the sweep takes the button away then.
CLICK_WINDOW_S = 48 * 3600
# How often the sweep reads the calendar again for one live offer.
RECHECK_S = 1800
KEEP_S = 8 * 86400
DEFAULT_MINUTES = 30
MAX_MINUTES = 240
GRACE = timedelta(minutes=15)
THREAD_CHARS = 4000
# A calendar's own short meeting is 5 or 10 minutes under the length said.
LENGTH_SLACK = 10

BUSY_LINE = ":hourglass_flowing_sand: Staging the invite..."
GONE_LINE = ":information_source: This invite has its answer. Nothing was done."

_ADDR = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
# A sentence of the reply that says yes to a time.
_YES = re.compile(
    r"\b(?:works?|working|good|great|excellent|perfect|fine|ok(?:ay)?|sounds|see you|talk (?:to you )?then|"
    r"confirm(?:s|ed|ing)?|book(?:ed)?|let'?s (?:do|go|plan|meet|say|aim|lock)|let us|"
    r"(?:is|are|be) best|suits|so does|happy to|glad to|look(?:ing)? forward|i'?ll be there|"
    r"would be (?:great|good|perfect|ideal|best)|it is(?=\s*(?:[.!,]|$))|(?:i|we) can (?:do|make|meet|join)|"
    r"count me in|lock(?:ed)? (?:it )?in|take (?:it|that|the)|grab)\b", re.I)
# Of these, the ones that say it of the time, not of a thing that happens then.
_SUITS = re.compile(r"\b(?:works?|suits?|(?:i|we) can (?:do|make|meet)|(?:is|are|would be)\s+(?:\w+\s+)?"
                    r"(?:good|great|fine|perfect|best|better|ideal|ok(?:ay)?))\b", re.I)
# A yes to every time offered ("Either works for me", "both of those times are fine", "I can do either").
_ALL_OF_THEM = re.compile(r"(?<!you )\b(?:either|both|(?:any|all) of (?:them|these|those|the))\b(?!\s+(?:way|of\s+us)\b)", re.I)
_FREE = re.compile(r"\b(?:free|available|could (?:do|make))\b", re.I)
# What a time after a colon stands for ("Conflict: Tuesday at 2:15").
_BUSY_LABEL = re.compile(r"\b(?:conflicts?|busy|unavailable|taken|blocked)\b[^.!?\n]*:\s*$", re.I)
# A yes on its own, beside a bare time ("Yes, 2:15 PM on Tuesday").
_AGREES = re.compile(r"(?:yes|yep|yeah|yup|sure|absolutely|definitely)\b(?:[\s,]+(?:please|thanks|thank you|thing)\b)*", re.I)
# The words that end in it, with a greeting or a thank-you before it.
_SAYS_YES = re.compile(rf"(?:(?:hi|hello|hey|thanks|thank you)\b[^,.!?\n]{{0,20}}[,.!]\s*)?{_AGREES.pattern}[\s.,!:;–—-]*", re.I)
# A sentence that says the owner is away: its time is not taken.
_AWAY = re.compile(r"\b(?:i'?m|i am|i will be|i'?ll be)\s+(?:away|out|traveling|travelling|on leave)\b",
                   re.I)
# A day that is no longer open ("Tuesday is out").
_DAY_OUT = re.compile(r"(?<!rest of )\b(?:mon|tues|wednes|thurs|fri|satur|sun)day(?:['’]s|\s+is)\s+(?:out|full|gone|off)\b"
                      r"(?![\s-]+(?:of|otherwise|campus|site)\b)", re.I)
# The reply asks them for the invite, or says theirs is coming.
_ASKS_THEM = re.compile(
    r"\b(?:please|could you|can you|would you|feel free to|go ahead and|if you)\s+(?:\w+\s+){0,2}?"
    r"(?:send|forward|share)\b[^.?!\n]{0,30}\b(?:invite|invitation|calendar hold|meeting link|zoom link)"
    r"|\b(?:look(?:ing)?\s+(?:out\s+)?for|watch for|wait for|accept)\s+(?:your|the|their)\s+"
    r"(?:calendar\s+)?(?:invite|invitation)", re.I)
# Their message says they send the invite. "You will send" asks him.
_THEY_SEND = re.compile(
    r"\b(?:i|we|she|he|they)\s*(?:'ll|will|am going to|are going to|is going to|'m going to|'re going to|"
    r"can|shall)\s+(?:\w+\s+)?(?:send|forward|set up|put|schedule|share)\b[^.?!\n]{0,40}?"
    r"\b(?:invite|invitation|calendar|zoom|teams|webex|meet link|meeting link)"
    r"|\b(?:invite|invitation)s?\s+(?:will\s+)?(?:to\s+follow|is\s+on\s+(?:its|the)\s+way|coming)"
    r"|\byou(?:'ll| will| should)\s+(?:get|receive|see)\s+(?:an?|the)\s+(?:calendar\s+)?(?:invite|invitation)"
    r"|\b(?:i|we)(?:'ve| have)?\s+(?:just\s+)?sent\s+(?:you\s+)?(?:an?|the)\s+(?:calendar\s+)?"
    r"(?:invite|invitation)", re.I)
# The reply says the owner sends the invite himself.
_HE_SENDS = re.compile(r"\bi(?:'ll| will| am going to|'m going to)\s+(?:\w+\s+){0,2}?send\b[^.?!\n]{0,30}"
                       r"\binvit", re.I)
# Outlook's own meeting responses ("Accepted: <subject>"): an invite exists.
_CALENDAR_RESPONSE = re.compile(
    r"^\s*(?:accepted|tentative|tentatively accepted|new time proposed)\s*:", re.I)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY_WORD = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day|s|sday|nesday|rsday|urday|r|rs)?\b\.?",
                       re.I)
_NUM_DATE = re.compile(r"(?<![\d/])(\d{1,2})/(\d{1,2})(?:/(?:\d{4}|\d{2}))?(?![\d/])")
_REL_DAY = re.compile(r"\b(today|tomorrow)\b", re.I)
_ANY_CLOCK = re.compile(r"(?<![\d:])\d{1,2}(?::\d{2})?\s*[ap]\.?\s*m\b|(?<![\d:])\d{1,2}:\d{2}\b"
                        r"|\bat\s+\d{1,2}\b|\bnoon\b", re.I)
# "2:15 p.m. works" is one clause: the full stop there ends no sentence.
_CLAUSE = re.compile(r"\n+|(?<=[.!?;])(?!(?<=[ap]\.m\.)\s+(?-i:[a-z]))\s+(?=[A-Z])|,?(?<!anything)(?<!any time)\s+but\s+"
                     r"|,\s+so\s+(?!(?:long|do|does|is|are|will|would|can)\b)", re.I)

# What an answer that names a day or a clock can say (_takes).
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?"
          r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?")
# A sentence that sets a time rather than asks about it ("see you Tue Dec 1 at 2").
_SETS = re.compile(rf"\b(?:let'?s|let us|(?<!to )see you (?:then|on|at|next|this|\w+day|tomorrow|{_DAY_WORD.pattern}|{_MONTH}\s+\d)"
                   r"|talk (?:to you )?then|plan(?:ning)? (?:on|for)|"
                   r"(?:is|are) (?:set|confirmed|booked|noted)|i'?ll (?:call|see|meet|send))\b", re.I)
# "I did not see you", "if I see you", "Lee will see you": who sees whom, and no time set.
_SEES = re.compile(r"(?:\b(?:i|we|he|she|they|not|never|may|might|could|maybe|perhaps|if|when|(?!(?:i|we)\b)\w+\s+will)|n['’]t|\b(?:he|she|they)['’]ll)\s+see you\b",
                   re.I)
# A weekday with its date beside it ("Tue Dec 1", "Tuesday, December 1").
_DATE_ON = re.compile(rf"{_DAY_WORD.pattern}\W+{_MONTH}\s+\d", re.I)
_NTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b", re.I)
# "Tuesday the 1st", and not the "3rd floor" of the same sentence.
_WEEKDAY_NTH = re.compile(_DAY_WORD.pattern + r"[,\s]+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)\b", re.I)
_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH})(?![a-z])", re.I)
_MONTH_DAY_NTH = re.compile(rf"\b({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.I)
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
# A month with no day of it ("in January"); "may" and "march" are words too.
_LONE_MONTH = re.compile(rf"\b(?:in|of|this|early|mid|late)[\s-]+({_MONTH})(?!\s+\d)|\b(january|february|april|june|july"
                         r"|august|september|october|november|december)\b(?!\s+\d)", re.I)
_MONTHS3 = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_WEEKDAY = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\b"
# A bare number right after the weekday ("Tuesday 8 at 2:15 PM").
_BARE_DAY = re.compile(rf"\b{_WEEKDAY}\.?,?\s+(?:the\s+)?(\d{{1,2}})\b"
                       r"(?!\s*(?:[:/-]|\.?\d|–|to\b|until\b|[ap]\.?\s?m\b|o['’]?clock|min|hour|people))", re.I)
# The word beside the weekday can mean more than one date.
_WHICH_DAY = re.compile(
    rf"\b(?:next|following|last|past|other|any|every|each|first|second|third|fourth|the\s+(?:1st|2nd|3rd|4th))\s+{_WEEKDAY}"
    rf"|\b{_WEEKDAY}\s+(?:after|following|next(?!\s+week)|week)\b(?!\s+\d)|\bweeks\b|\bfortnight\b"
    rf"|\bweek\s+(?:from|after|of|later)\b|\ba\s+week\s+(?:on\s+)?{_WEEKDAY}"
    r"|\b(?:any|every|each|following|other)\s+week\b|\b(?:next|following|new)\s+(?:month|year)\b"
    rf"|(?:\bon|\b{_WEEKDAY},?)\s+the\s+[a-z]*(?:-?(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth)|tenth"
    r"|eleventh|twelfth|teenth|tieth)\b(?!\s+(?:one|option|choice|slot|time|window))", re.I)
_DAYS = re.compile(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)days\b", re.I)  # a habit, not a date
_THIS_DAY = re.compile(rf"\b(?:this|coming)\s+(?:coming\s+)?{_WEEKDAY}", re.I)
_WEEK = re.compile(r"\b(this|next)\s+week\b", re.I)
# What the day is compared with is not the day they take ("later than 2" is a limit).
_COMPARED = re.compile(r"(?<!later )(?<!earlier )(?<!sooner )\b(?:than|except(?:ing)?(?:\s+for)?|excluding|apart from"
                       rf"|aside from|besides)\b(?:[^,;.?!\n]|,(?=\s*{_MONTH}))*", re.I)
_NOT_A_NO = re.compile(r"\b(?:why\s+not|not?\s+(?:an?\s+)?(?:problem|worries|issue|conflict)s?"
                       r"|can(?:['’]?t|\s?not)\s+wait(?!\s+(?:until|till|for|that)))\b", re.I)
_SAYS_NO = re.compile(r"\b(?:not?|never|none|nor|neither|hardly|any(?:thing| time) but|(?:earlier|later|sooner)\s+than\s+(?:i|we)\b|too\s+(?:early|late|soon|tight)|hard(?!\s+stop)"
                      r"|difficult|tough|tricky"
                      r"|(?:would|could|might)(?:\s+|['’]ve\s+)(?:have\s+)?(?:been|worked)|used\s+to\s+(?:be|work)"
                      r"|was\s+(?:good|fine|great|perfect|free|open|ok(?:ay)?)(?!\s+(?:to|\w+ing)\b))\b|n['’]t\b", re.I)
# The words beside the time make it a maybe.
_UNSURE = re.compile(r"\b(?:if|might|maybe|perhaps|possibly|potentially|probably|whether|wish|for now|"
                     r"in general|tentative(?:ly)?|works?\s+for\s+(?-i:[A-Z][a-z]+)\b(?!\s+(?:and|as well|too)\b)|generally|usually|normally|typically|back-?up|fall-?back|in (?:principle|theory)|"
                     r"could(?!\s+(?:(?:you|we|i|do|make)\b|work\s+(?:great|well|perfectly|nicely)))|"
                     r"works?\s+only|only\s+works?|only(?=\W*$)|may\s+(?:be|work|fit|suit|do|still|well))\b", re.I)
_DAY_OR_CLOCK = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\b|\d{1,2}(?::\d{2})?\s*[ap]\.?m\b|\d{1,2}:\d{2}|noon\b"
# "only" beside a way or a place to meet ("only on Zoom", "by phone only")
# limits the yes; beside a length, a day or a clock it does not.
_HOW = (rf"(?:remotely\b|(?:on|by|via|over|in|with|through|at)\s+(?!(?:case|fact|total)\b|(?:(?:the|that|this)\s+)?(?:{_DAY_OR_CLOCK}|{_MONTH}"
        r"|\d|days?\b|dates?\b|time\b|hour\b|slot\b|week|morning|afternoon|evening)))")
_ONLY_HOW = re.compile(rf"(?:(?:and|but|though)\s+)?(?:only\s+{_HOW}|{_HOW}[^.?!]*\bonly(?:\s+please)?\W*$)", re.I)
_YES_ONLY_HOW = re.compile(rf"\bonly\s+{_HOW}", re.I)
# A sentence is read in pieces: the one with the time, and what stands
# beside it ("Tue Dec 1 at 2 PM works | no need to send an agenda").
_CONDITION = (r"(?:if|unless|(?:as|so) long as|assuming|provid(?:ed|ing)(?!\s+(?:by|in|on|at|to|for|with|below|above|here)\b)"
              r"|pending|subject to|contingent|conditional|depend(?:s|ing)|on (?:the )?condition"
              r"|once(?!\s+(?:again|more))|when\s+(?:my|the|our|i|it)\b)")
_PIECE = re.compile(rf"[,;:]\s+|\s+[-–—]+\s*(?=\D)|\s*[()]\s*|(?<!see)(?<!ask)(?<!know)(?<!check)(?<!only)\s+(?=(?:only\s+)?{_CONDITION}\b)|\s+(?:though|although|because)\s+"
                    rf"|\s+so\s+(?=(?:i|we|it|{_DAY_OR_CLOCK})\b)|\s+and\s+(?=(?:i|we|no|not|(?-i:[A-Z])[a-z]+\s+(?:is|will|can|won))\b)",
                    re.I)
# A piece that goes on with the time before it ("Tue Dec 1 at 2 PM, which is fine").
_GOES_ON = re.compile(r"(?:(?:which|that)\b|(?:my|our|your|their)\s+(?:local\s+)?time\b|(?:is|are|was|works?|sounds?|looks?|suits?|does|"
                      r"would|could|might|may|should|will)\b(?!\s+(?:you|we|i|there)\b)|(?:is|does|wo|ca|would)n['’]t\b)", re.I)
# "If that still works for you", "if you need me", "once you have a room": no condition on the time.
_POLITE_IF = re.compile(r"(?:and\s+)?if\s+(?:(?:it|that|this|the (?:time|slot))(?:['’]s|\s+is|\s+\w+s)?\s+"
                        r"(?:(?:still|also)\s+)?(?:works?|ok(?:ay)?|fine|good|open|available|free|suits?|convenient)\b(?!\s+\w+er\b)"
                        r"|you(?:['’]d)?\s+(?:like|prefer|want|wish|need)|(?:needed|easier|helpful|possible|necessary)\b)", re.I)
# They look first, and answer later: the object is the time, their calendar or nothing.
_CHECKS = re.compile(
    r"(?:\b(?:let (?:me|us)|i['’]ll|(?:i|we)?\s*(?:will|need to|have to|must)|(?:days?|weeks?|hours?|minutes?|moment|time) to)"
    r"\s+(?:have to\s+)?(?:double[- ]?)?(?:check|confirm|see|ask|verify|get back)|^(?:still\s+)?(?:double[- ]?)?checking)\b"
    r"(?:\s+back)?(?:\s+to\s+you)?(?![^.?!\n]*\babout\b)"
    r"\s*(?:$|[.!]|with\b|(?:on\s+)?(?:(?:my|our|the|that|this)\s+)?(?:calendars?|schedules?|time|dates?|availability|travel|flights?)\b"
    r"|(?:it|that|this|whether)\b(?!\s+the\b)|if\s+(?:it|that|this|i(?:['’]m|\s+am)\s+free|i\s+can\s+(?:make|do))\b"
    rf"|today|tomorrow|tonight|later|soon|shortly|asap|first|though|and\b|by\b|on\s+(?:{_DAY_OR_CLOCK}))", re.I)
# Another sentence takes the time back or fills it.
_TAKES_BACK = re.compile(
    r"^(?:(?:actually|oh|sorry|wait|unfortunately|sadly)\s+)*no(?:\s+wait)?$|^not\s+(?:for\s+)?(?:me|us)\b|\b(?:scratch that|never ?mind|on second thought)\b"
    r"|^(?:teaching|travell?ing|flying|(?:in\s+)?class|busy|booked|away|taken|gone)$"
    r"|^(?:sorry\s+)?(?:none|neither|nothing)\b(?!\s+of\s+us\s+(?:needs?|minds?)\b)"
    r"|\b(?:those|these|they|that|it|this|which|both)\s+(?:\w+\s+)?(?:(?:do|does|did|wo|is|are|ca|would)n['’]?t|(?:\w+\s+)?not|no longer)"
    r"(?:$|\s+(?:\w+\s+){0,2}?(?:work|good|possible|fit|free|suit|feasible|doable|ideal|great|ok(?:ay)?)\b)"
    r"|\b(?:i|we)(?:['’](?:m|re|ll))?\s+(?:\w+\s+)?(?:can['’]?t|cannot|can not|won['’]?t|not|unable)\b(?:\s+be)?(?:\s+(?:able|free|available))?"
    r"(?:\s+to)?(?:\s+(?:make|do|meet|come|attend|join))?(?:\s+(?:it|that|this|them|those|either|any|then|after all|anymore|now))*\s*$"
    r"|\b(?:i|we)(?:['’](?:m|re|ve)|\s+(?:am|are|have|teach|fly|will be))\b[^.?!\n]*(?<!by )(?<!you )(?<!free )(?<!available )(?<!open )"
    r"\b(?:then|at that time)$", re.I)
_MAYBE_ALONE = re.compile(r"(?:i (?:think|guess|believe|hope)|maybe|probably|possibly|perhaps|tentatively|hopefully)$", re.I)
# Asked after a time that no word says yes to ("Tue Dec 1 at 2 PM. Does that work?").
_ASKS_BACK = re.compile(r"(?:right|correct|yes|ok(?:ay)?|good|fine|possible|free|available)\b[^?]*\?"
                        r"|(?:does|would|will|is|are|could)\s+(?:that|this|it|you)\b[^?]*"
                        r"\b(?:work|ok(?:ay)?|good|fine|suit|possible|free|available)\b[^?]*\?", re.I)
_ASKING = re.compile(r"(?:and\s+|or\s+)?(?:does|do|is|are|can|could|would|will|should|shall|may|how|what|which)\b", re.I)
_ZONE_NAMES = "mt mst mdt mountain et est edt eastern ct cst cdt central pt pst pdt pacific"
# The words that only join a day and a clock ("Yes, Tuesday at 2:15 then").
_JOINS = frozenset(f"at on then it is it's please thanks thank you for me this next my your local time {_ZONE_NAMES}".split())
# The words that can stand beside a time that no word says yes to
# ("I prefer Tuesday at 2, please"); any other may refuse it or fill it.
_BESIDE_A_TIME = frozenset("""
    a absolutely again all am and at available be best better day definitely do does easiest exactly first fine for free go going happy
    have hello hey hi i i'd i'll i'm ideal in is it it's just let let's like local me meet my of ok on one open option please prefer
    preference second see slight slot still sure take talk that the then this those time to today tomorrow two us we we'd we'll we're well
    will window with yeah yep yes you you're your
""".split() + _ZONE_NAMES.split())
_FILLS = re.compile(r"\bthank(?:s|\s+you)?\s+for\b|\boffer|\bhave\b(?!.*\b(?:preference|open|free|available|time|slot)\b)", re.I)
_WOULD_BUT = re.compile(r"\bwould\b[^\n]*\b(?:but|however|unfortunately|sadly|alas)\b", re.I)
_PREFERS = re.compile(r"\?|\b(?:better|best|prefer\w*|rather|instead|ideal(?:ly)?|how about|what about|easier)\b", re.I)
_CLOCK_WORD = r"(?:\d{1,2}(?::\d{2})?(?:\s*[ap]\.?\s?m\b\.?)?|noon\b)"
# A day by which the other side sends or does a thing, with or without its
# clock ("could you review the form by Friday at 5 PM?"). "Come by Tuesday"
# and "finish by Tuesday at 3" can be the meeting, and "if I can ..., I can
# ..." is a new sentence about it: those stay a time.
_DEADLINE = re.compile(r"\b(?:(?:could|can|would|will)\s+you|please)\s+(?:\w+\s+)?(?:send|share|sign|return|submit|review|read|upload"
                       r"|fill|confirm|get\s+(?:me|us)|let\s+(?:me|us)\s+know)\b"
                       r"(?![^?]*\b(?:meet|talk|call|chat|speak|instead|better|prefer\w*|rather|free|fit|squeeze)\b)"
                       r"(?:(?!\bif\b|\b(?:i|we|you)\s+(?:can|could|will)\b|,\s*(?:i|we|you)\b)[^?])*"
                       r"(?<!come )(?<!stop )(?<!drop )(?<!swing )(?<!here )(?<!start )"
                       rf"(?P<by>\bby\s+(?:{_CLOCK_WORD}\s+(?:on\s+)?)?(?:(?:this|next)\s+)?{_WEEKDAY}"
                       rf"(?:\s+at\s+{_CLOCK_WORD}|\s+(?=\d{{1,2}}(?::\d{{2}})?\s*[ap]\.?\s?m\b){_CLOCK_WORD})?)", re.I)
# Another time with no day and no full clock ("a bit later would be better", "can we do 3 instead").
_NOT_CLOCK = r"(?!\s*(?:[:/.-]\s?\d|min|hour|people|students?|slides?|pages?|of\b))"
_SHIFT = re.compile(rf"(?=.*\b(?:better|best|prefer\w*|rather|instead|ideal(?:ly)?|easier)\b).*(?:\b(?:later|earlier|another|different)\b"
                    rf"|(?<!the )\bsooner\b|(?<![\w:./-])\d{{1,2}}\b{_NOT_CLOCK})"
                    rf"|\b(?:do|make(?: it)?|(?:how|what) about|(?:move|push) (?:it|this) to)\s+(?P<hour>\d{{1,2}})\b{_NOT_CLOCK}", re.I)
# A day or a clock that names a thing and no time to meet ("the Tuesday draft", "the 4 PM seminar").
_NAMES_A_THING = re.compile(
    rf"\b((?i:the|my|our|your|a|his|her|their|last|this)\s+)(?i:{_DAY_OR_CLOCK})(?:\s+(?i:morning|afternoon|evening))?\s+"
    r"(?!(?i:slots?|times?|options?|one|windows?|dates?|choice|openings?|appointments?|meetings?|calls?|at|on|in|or|and|for|to|then|please|if|it"
    r"|i|we|works?|is|was|has|would|should|could|can|might|may|will|won|sounds?|looks?|suits?|fits?|does\w*|do|seems?|conflicts?|clash\w*"
    r"|overlaps?|morning|afternoon|evening|night|my|our|your|their|local|mountain|eastern|central|pacific|but|so|as|instead"
    rf"|with|than|{_MONTH})\b)(?=[a-z]{{3,}})")
# A clock that limits the start and does not name it ("by 4 PM", and not "stop by at 4 PM").
_NEAR = r"(?:(?:at|about|around)\s+)*"
_CLOCKS = rf"(?:{_CLOCK_WORD}\s*(?:-|–|to\b|until\b)\s*)?{_CLOCK_WORD}"
# "2 PM or any time Wednesday": the clock before it is a start, and another day is open.
_ANY_TIME_ON = re.compile(rf"\bany\s?time\s+(?:on\s+)?(?:{_WEEKDAY}|tomorrow\b)(?!\W+(?:{_MONTH}|\d))", re.I)
_BOUND = re.compile(
    rf"\b(?:after|before|between|until|till|past|since|by(?!\s+at\b)|than|(?:stop|leave|done|finish)\s+(?=at\b)"
    rf"|(?:from|starting)(?!\s+{_NEAR}{_CLOCK_WORD}[\s,]+for\s+(?:\w+[\s-]+){{1,3}}?(?:min|hour)))\s*\b"  # "from 2 PM for an hour" is a start
    rf"{_NEAR}{_CLOCK_WORD}(?!\.?\s*(?:[ap]\.?\s?m\b\.?)?\s*(?:[a-z]{{2,4}}\s*)?(?:-|–|to\b|until\b|till\b)\s*\d)(?!:?\d)"
    rf"|(?<![\d:]){_CLOCK_WORD}\s*(?:onwards?|(?:or|and)\s+(?!{_ANY_TIME_ON.pattern})(?:later|earlier|any\s?time|(?:after|before)(?!\s+{_NEAR}{_CLOCK_WORD})))\b", re.I)
_OR_LATER = re.compile(r"(?<![\d:])(\d{1,2})(?=\s*(?:onwards?|(?:or|and)\s+(?:later|after|earlier|before))\b)", re.I)
_BETWEEN = re.compile(rf"\bbetween\s+({_CLOCK_WORD})\s*and\s+({_CLOCK_WORD})", re.I)
# "From 2 until 3 PM", and not "Dec 1 until 3 PM".
_UNTIL = re.compile(rf"((?:\b(?:from|at)\s+)\d{{1,2}}|(?<![\d:])\d{{1,2}}(?::\d{{2}})?\s*[ap]\.?\s?m\b\.?|(?<!\d)\d{{1,2}}:\d{{2}})\s+(?:until|till)\s+(?={_CLOCK_WORD})", re.I)
# A clock that a word about it follows ("2:15 PM is a bit late"), and no place ("2:15 is on my calendar").
_OUR_ZONE = rf"(?:\s+(?:{_ZONE_NAMES.replace(' ', '|')}|(?:your|our|my|local)\s+time)\b)*"
_SAYS_OF_IT = re.compile(rf"{_CLOCK_WORD}(?!:|\d|\s*[ap]\.?\s?m\b)(?!{_OUR_ZONE}(?:['’]s)?\s+(?:is\s+)?(?:in|on|at|by|via|over|for|with)\b)"
                         rf"(?={_OUR_ZONE}(?:['’]\w|\s+\w))", re.I)
_TWO_CLOCKS = re.compile(r"(?<![\d:])\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?\s*)?(?:or|and|/|,)\s*(?:at\s+)?"
                         r"\d{1,2}(?::\d{2}|\s*[ap]\.?m|\b(?!\s*(?:min|hour|of|people)))|\d\.\d", re.I)
_UPTO = re.compile(r"\b(?:before|until|till|by|earlier|sooner|stop|leave|done|finish)\b", re.I)
# A part of the day named with no clock; "good morning" and "this morning" are no answer.
_PART = re.compile(r"(?<!good )(?<!this )\b(morning|afternoon|evening|night)s?\b", re.I)
_PART_HOURS = {"morning": (0, 12), "afternoon": (12, 18), "evening": (17, 24), "night": (18, 24)}


# The zone names people type in small letters, which sched_agent does not read ("2 pm est").
_LOW_ZONES = "[ecmp][sd]?t|utc|gmt|bst|cest|cet"


def _zone_words(whose: str, alone: str) -> re.Pattern:
    """A clock, or a range, and the zone or the place whose time it is:
    "2 PM my time" (`whose` time is not ours), "2 PM mine" (`alone`),
    "London time", "in Boston"."""
    return re.compile(
        rf"(?<![\d:])(?i:{_CLOCKS})[\s,–—-]*(?i:works?[\s,]+(?:for me[\s,]+)?)?\(?"
        rf"(?:(?i:(?P<whose>(?:{whose})\s+(?:local\s+)?time(?!\s+(?:permit|allow|is\s+(?:flexible|limited|short|tight)))|(?<!\w)(?:{alone})))\b"
        r"|(?i:in\s+)?(?!(?i:same|any|start)\b)(?P<place>[A-Za-z]+(?:\s[A-Za-z]+){0,2}?)\s(?i:time)\b"
        rf"|(?P<low>{_LOW_ZONES})\b"
        r"|(?i:in)\s+(?P<city>[A-Z][a-z]+(?:\s[A-Z][a-z]+)?))")


# By who writes: in their answer "your time" is the owner's, in his own reply "my time" is.
_FAR_CLOCK = {False: _zone_words("my|our|their", r"mine|(?<!works )(?<!work )here(?!\s+(?:in|at|on)\b)"),
              True: _zone_words("your|their", "yours")}
_NEAR_CLOCK = {False: re.compile(rf"\byour\s+(?:local\s+)?time\b|{_CLOCK_WORD}\s+yours\b", re.I),
               True: re.compile(rf"\bmy\s+(?:local\s+)?time\b|{_CLOCK_WORD}\s+(?:here|mine)\b", re.I)}
# The same said once for the clocks beside it ("Tuesday at 2 works - my time", "Times below are in my time zone:").
_FAR_ASIDE = {own: re.compile(rf"(?:(?:that|this|it)(?:['’]s|\s+is)\s+)?(?:(?:all|these|the)\s+)*(?:times?\s+)?(?:(?:below|above|listed)\s+)?"
                              rf"(?:are\s+)?(?:in\s+)?(?:{whose})\s+(?:local\s+)?time(?:\s?zone)?", re.I)
              for own, whose in ((False, "my|our"), (True, "your"))}
# A clock in words that name no zone, and what says that the one after it is the same time.
_SPOKEN = re.compile(rf"(?<![\d:])(?:{_CLOCK_WORD}\s*(?:-|–|to\b|until\b)\s*)?(?:\d{{1,2}}(?::\d{{2}})?\s*[ap]\.?\s?m\b\.?|\d{{1,2}}:\d{{2}}\b"
                     r"|(?<=at )\d{1,2}\b|noon\b)", re.I)
_SAME_TIME = re.compile(r"[\s,;–—-]*(?:[(/=]\s*)?(?:(?:(?:which|that|this|it)(?:['’]s|\s+is)|is|so|i\.?\s?e\.?)[\s,:]*)?(?:at\s+)?", re.I)
# Places people name for their clock that the zone database does not, by region.
_PLACES = {
    "eastern": "boston|massachusetts|connecticut|maine|vermont|new hampshire|new jersey|new york state|philadelphia|pittsburgh"
               "|pennsylvania|washington dc|dc|maryland|baltimore|virginia|north carolina|south carolina|georgia|atlanta|florida"
               "|miami|ohio|michigan|ann arbor|east coast",
    "central": "texas|austin|houston|dallas|illinois|wisconsin|madison|minnesota|minneapolis|iowa|missouri|st louis|louisiana"
               "|new orleans|oklahoma|kansas|arkansas|alabama|mississippi|tennessee|nashville",
    "mountain": "colorado|boulder|utah|salt lake|wyoming|montana|new mexico|albuquerque",
    "pacific": "california|san francisco|bay area|san diego|seattle|oregon|portland|nevada|las vegas|la|west coast"}
# "Tue" or "December 1" with a comma after it: the rest of the date follows.
_MONTH_ALONE = re.compile(rf"{_WEEKDAY}\.?|(?:next|this)\s+week", re.I)
_LONE_HOUR = re.compile(r"\b(at|after|before|between|from|until|till|past|since|by|than|or)\s+(\d{1,2})\b"
                        r"(?!\s*(?:[:/-]|\.?\d|–|to\b|and\b|[ap]\.?\s?m\b|min|hour|people|of\b))", re.I)


# ── small helpers ─────────────────────────────────────────────────────

def _sts():
    import sched_thread_state
    return sched_thread_state


def _oc():
    import offer_check
    return offer_check


def _acc():
    import sched_acceptance
    return sched_acceptance


def _dt(s) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return d


def _aware(d: datetime, tz) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=tz)


def _same(a, b) -> bool:
    da, db = _dt(a), _dt(b)
    return bool(da and db and da.tzinfo and db.tzinfo and da == db)


def _in_window(start, end, window: dict) -> bool:
    """A meeting from `start` to `end` lies inside the window they took and
    is about as long as the meeting the offer states; False when a time is
    missing."""
    s, e, first, last = _dt(start), _dt(end), _dt(window.get("start")), _dt(window.get("end"))
    if not all(d and d.tzinfo for d in (s, e, first, last)):
        return False
    minutes = (e - s).total_seconds() / 60
    return first <= s < e <= last and abs(minutes - int(window.get("minutes") or 0)) <= LENGTH_SLACK


def _is_time(e: dict, event: dict) -> bool:
    """A card's event `e` is at the time looked for. For a window
    (`"window": true`) it lies in it, belongs to no other thread and has
    nobody on it whom the offer did not go to."""
    if not event.get("window"):
        return _same(e.get("start"), event.get("start"))
    return (_in_window(e.get("start"), e.get("end"), event) and _event_people(e) <= set(event.get("asked") or ())
            and (e.get("conversation_id") or "") in ("", event.get("conversation_id") or ""))


def addresses(text) -> list[str]:
    """The addresses in a header line (a list or a string), lower case, in order."""
    blob = ",".join(str(x) for x in text) if isinstance(text, (list, tuple)) else str(text or "")
    out: list[str] = []
    for a in _ADDR.findall(blob):
        a = a.lower().strip(".'")
        if a not in out:
            out.append(a)
    return out


def invitees(to, user) -> list[str]:
    """Who the invite goes to: the reply's To line, never the owner, never
    a no-reply address (skills/scheduling-rules.md: nobody only CC'd)."""
    skip = {str(a).lower() for a in user or ()}
    bad = _acc().NOT_AN_ATTENDEE
    return [a for a in addresses(to) if a not in skip and not bad.search(a)]


def own_words(text: str) -> str:
    """A message's own words: HTML made text and quoted history cut, by
    the thread reader's markers (sched_thread_state.new_text) and the draft
    gate's (offer_check.QUOTE_SPLIT_RE, which also finds an Outlook header
    block whose "From:" ends its line)."""
    return _oc().QUOTE_SPLIT_RE.split(_sts().new_text(str(text or "")), maxsplit=1)[0]


def _clauses(text: str) -> list[str]:
    return [c.strip() for c in _CLAUSE.split(text or "") if c and c.strip()]


def _not_free(clause: str) -> bool:
    clause = _NOT_A_NO.sub(" ", clause)
    return bool(_oc().NOT_OFFERED_RE.search(clause) or _AWAY.search(clause) or _DAY_OUT.search(clause))


def _says_no(core: str) -> bool:
    """The words beside a time refuse it ("is hard", "does not work")."""
    return _not_free(core) or bool(_SAYS_NO.search(_NOT_A_NO.sub(" ", core)))


def _dates_at(clause: str) -> list[tuple[int, tuple[int, int]]]:
    """(where, (month, day)) for each date a clause names, a year left aside."""
    def month(word: str) -> int:
        return _MONTHS3.index(word[:3].lower()) + 1

    out = [(m.start(), (month(m[1]), int(m[2]))) for m in _MONTH_DAY_NTH.finditer(clause)]
    out += [(m.start(), (month(m[2]), int(m[1]))) for m in _DAY_MONTH.finditer(clause)]
    out += [(m.start(), (int(m[1]), int(m[2]))) for m in _NUM_DATE.finditer(clause)]
    return sorted(out + [(m.start(), (int(m[2]), int(m[3]))) for m in _ISO_DATE.finditer(clause)])


def _dates(clause: str) -> set[tuple[int, int]]:
    """The (month, day) dates a clause names."""
    return {d for _, d in _dates_at(clause)}


def _no_day(clause: str) -> str:
    """The clause without the words that name its day: its clock is left."""
    for rx in (_DAY_WORD, _MONTH_DAY_NTH, _DAY_MONTH, _ISO_DATE, _NUM_DATE, _NTH, _REL_DAY):
        clause = rx.sub(" ", clause)
    return clause


def _says_day(clause: str, dt: datetime) -> bool | None:
    """True or False when the clause names days and `dt`'s day is or is not
    among them; None when it names none."""
    days = {m.group(1).lower() for m in _DAY_WORD.finditer(clause)}
    dates = _dates(clause)
    if not (days or dates or _REL_DAY.search(clause)):
        return None
    return dt.strftime("%a").lower() in days or (dt.month, dt.day) in dates


def _says_clock(clause: str, dt: datetime) -> bool | None:
    """True or False when the clause names clock times and `dt`'s is or is
    not among them; None when it names none."""
    if not _ANY_CLOCK.search(clause):
        return None
    h12, mm, h24 = str(dt.hour % 12 or 12), f"{dt.minute:02d}", str(dt.hour)
    ap, other = ("a", "p") if dt.hour < 12 else ("p", "a")
    lead = r"(?<![\d:])"
    if mm == "00":
        alts = [rf"{lead}{h12}(?::00)?\s*{ap}\.?\s*m\b", rf"\bat\s+{h12}(?::00)?\b(?!\s*{other}\.?\s*m|:\d)",
                rf"{lead}{h12}\s*o'?clock\b", rf"{lead}{h24}:00\b(?!\s*{other}\.?\s*m)"]
        if dt.hour == 12:
            alts.append(r"\bnoon\b")
    else:
        alts = [rf"{lead}{h12}:{mm}(?!\d)(?!\s*{other}\.?\s*m)", rf"{lead}{h24}:{mm}\b"]
    return bool(re.search("|".join(alts), clause, re.I))


def _day_meant(clause: str, dt: datetime, now: datetime) -> bool:
    """The words of the clause that name its day can mean the date of `dt`,
    an offered time (True when it names none). A date decides ("Tuesday
    the 8th", "next Tuesday, Dec 8"), as does "this week"; "this Tuesday"
    is the next one; "next Tuesday" alone can be two dates, so it means
    none. A month with no day of it must be the offered month; a bare
    number after the weekday is its day or the hour."""
    day, today = dt.date(), now.astimezone(dt.tzinfo).date()
    words, dates = {m.group(1).lower() for m in _DAY_WORD.finditer(clause)}, _dates(clause)
    if words and dt.strftime("%a").lower() not in words:
        return False
    which = _WHICH_DAY.search(clause)
    if which and not (dates and which.group().lower().startswith("next")):
        return False
    nths = {int(d) for d in _NTH.findall(clause)}
    if (dates and dates != {(day.month, day.day)}) or (nths and nths != {day.day}):
        return False
    if dates:
        return True
    if any((a or b)[:3].lower() != day.strftime("%b").lower() for a, b in _LONE_MONTH.findall(clause)):
        return False
    hours = set() if _ANY_CLOCK.search(clause) else {dt.hour % 12 or 12}
    if any(int(n) not in hours | {day.day} for n in _BARE_DAY.findall(clause)):
        return False
    if any((day - today).days != (w.lower() == "tomorrow") for w in _REL_DAY.findall(clause)):
        return False
    if _THIS_DAY.search(clause) and not 0 <= (day - today).days < 7:
        return False
    weeks = ((day - timedelta(days=day.weekday())) - (today - timedelta(days=today.weekday()))).days // 7
    return all(weeks == (w.lower() == "next") for w in _WEEK.findall(clause))


def _on_day(text: str, tz, now: datetime) -> Callable[[int], datetime]:
    """The day that a clock at a place in the text stands on: the date
    before it, else the first one, else `now`. Two zones can have one
    clock on one side of a clock change and not on the other."""
    from sched_agent import _resolve_year
    days = [(at, d) for at, (month, day) in _dates_at(text)
            for d in (_resolve_year(month, day, None, now.astimezone(tz).date()),) if d]

    def when(at: int) -> datetime:
        d = next((d for i, d in reversed(days) if i < at), days[0][1] if days else None)
        return datetime(d.year, d.month, d.day, 12, tzinfo=tz) if d else now
    return when


def _apart(zone, tz, when: datetime) -> bool:
    return when.astimezone(zone).utcoffset() != when.astimezone(tz).utcoffset()


def _far(m: re.Match, tz, when: datetime) -> str:
    """Why a _FAR_CLOCK match names another clock than `tz`: "whose" (a
    person's), "zone" (a zone or a place with other hours that day), or
    "unknown" (a capital word before "time" that no list knows); else ""."""
    if m.group("whose"):
        return "whose"
    import sched_agent
    from sched_render import REGION_ZONES, ZONE_LABELS
    if m.group("low"):
        mark = sched_agent._ZONE_AFTER.match(m.group("low").upper())
        zone = sched_agent._zone_named(mark, tz) if mark else None
        return "zone" if zone and _apart(zone, tz, when) else ""
    name = m.group("place") or m.group("city")
    low = re.sub(r"\s+city$", "", " ".join(name.lower().split()))
    if re.sub(r"\s+(?:standard|daylight)$", "", low) in REGION_ZONES or name.upper() in ZONE_LABELS:
        return ""  # sched_agent reads it on its own zone
    region = next((r for r, names in _PLACES.items() if low in names.split("|")), "")
    zone = ZoneInfo(REGION_ZONES[region][0]) if region else sched_agent._city_zone({"uk": "london"}.get(low, low))
    if zone is not None:
        return "zone" if _apart(zone, tz, when) else ""
    return "unknown" if m.group("place") and re.fullmatch(r"(?:[A-Z][A-Za-z]+\s?)+", name) else ""


def _far_clocks(text: str, own: bool, tz, now: datetime) -> list[tuple[re.Match, str]]:
    """The clocks of a text on another zone than the owner's, each with why (_far)."""
    when = _on_day(text, tz, now)
    return [(m, why) for m in _FAR_CLOCK[own].finditer(text) for why in (_far(m, tz, when(m.start())),) if why]


def _our_clock(clause: str, own: bool, tz, now: datetime) -> str | None:
    """The clause with the owner's clock alone, where it gives one time on
    two ("2 PM (4 PM my time)", "2 PM MT / 4 PM my time"), for each such
    pair; None when a time in it stands on another clock alone. `own`: the
    owner writes, so "my time" is his, and so is the time of a place that
    no list knows, when it stands beside no clock of his ("2 PM Arizona
    time")."""
    far = _far_clocks(clause, own, tz, now)
    if not far and not _NEAR_CLOCK[own].search(clause):
        return clause
    # Each clock as [start, end with its zone, "far" | "near" | "bare"].
    zoned = {c.end(): z.end() for c, z, _ in _placed(clause, tz) if not z.group("city")}
    clocks = [[m.start(), m.end(), "far"] for m, _ in far]
    clocks += [[m.start(), m.end(), "near"] for m in _FAR_CLOCK[own].finditer(clause)
               if m.group("place") and m.start() not in {a for a, _, _ in clocks}]  # a place with the owner's hours
    unknown = {m.start() for m, why in far if why == "unknown"} if own else set()
    for m in _SPOKEN.finditer(clause):
        if any(a < m.end() and m.start() < b for a, b, _ in clocks):
            continue
        label = re.compile(rf"\s*\(?(?:my|your)\s+(?:local\s+)?time\b|\s*(?:here|mine|yours|{_LOW_ZONES})\b", re.I).match(clause, m.end())
        end = label.end() if label else zoned.get(m.end())
        clocks.append([m.start(), end or m.end(), "near" if end else "bare"])
    clocks.sort()
    if all(kind == "far" for _, _, kind in clocks):  # "2 PM Arizona time (4 PM your time)"
        clocks = [[a, b, "near" if a in unknown else kind] for a, b, kind in clocks]
    gone: list[tuple[int, int]] = []
    gaps = [clause[a[1]:b[0]] for a, b in zip(clocks, clocks[1:])]
    lists = [bool(re.fullmatch(r"\s*,?\s*(?:or|and)\s+(?:at\s+)?", g, re.I)) for g in gaps]
    for i in range(len(gaps) - 1, -1, -1):  # "4 PM or 5 PM my time": both are theirs
        if lists[i] and clocks[i][2] == "bare" and clocks[i + 1][2] == "far":
            clocks[i][2] = "far"
    kinds, paired = [k for _, _, k in clocks], set()
    for i, gap in enumerate(gaps):
        pair = {kinds[i], kinds[i + 1]}
        lone_comma = gap.strip() == ","
        if len(pair) < 2 or not _SAME_TIME.fullmatch(gap) or (
                lone_comma and (pair != {"far", "bare"} or kinds.count("far") != kinds.count("bare"))) or (
                pair == {"near", "bare"} and "/" in gap):
            continue
        k = i if kinds[i] == ("far" if "far" in pair else "bare") else i + 1
        step = 1 if k > i else -1  # the others in its list go with it
        end = k
        while kinds[end] == "far" and 0 <= end + step < len(clocks) and kinds[end + step] == "far" and lists[min(end, end + step)]:
            end += step
        paired |= set(range(min(k, end), max(k, end) + 1))
        gone.append((clocks[i][1], clocks[end][1]) if step > 0 else (clocks[end][0], clocks[i + 1][0]))
    alone = [i for i, kind in enumerate(kinds) if kind == "far" and i not in paired]
    rest = clause
    for a, b in sorted(gone + [(clocks[i][0], clocks[i][1]) for i in alone], reverse=True):
        rest = rest[:a] + " " + rest[b:]
    if alone and not ("near" in kinds or _NEAR_CLOCK[own].search(rest)):
        if any(clocks[i][0] == m.start() not in unknown for m, _ in far for i in alone):
            return None
        rest = clause
        for a, b in sorted(gone, reverse=True):
            rest = rest[:a] + " " + rest[b:]
    return rest if _ANY_CLOCK.search(rest) or not (alone or gone) else None


def _placed(text: str, tz) -> list[tuple[re.Match, re.Match, ZoneInfo]]:
    """The clocks of a text, or the ranges, with a zone or a city beside
    them that sched_agent can place ("2 PM ET", "2 PM in London"): (the
    clock, the words of its zone, the zone)."""
    import sched_agent
    marks = ((c, sched_agent._ZONE_AFTER.match(text, c.end())) for c in re.finditer(_CLOCKS, text, re.I))
    return [(c, z, zone) for c, z in marks if z for zone in (sched_agent._zone_named(z, tz),) if zone is not None]


def _on_a_zone(text: str, tz) -> bool:
    """A clock here has a zone beside it that sched_agent can place ("2 PM MT")."""
    return any(not z.group("city") for _, z, _ in _placed(text, tz))


def _each_zone(text: str, tz, now: datetime) -> str:
    """The text with a zone named once for a list beside each of its clocks."""
    import sched_agent
    return sched_agent.zone_on_each(text, tz, now.astimezone(tz).date())


def _off_zone(text: str, tz, now: datetime) -> list[re.Match]:
    """The clocks of _placed on another zone than the owner's."""
    when = _on_day(text, tz, now)
    return [c for c, _, zone in _placed(text, tz) if _apart(zone, tz, when(c.start()))]


def _off_clock(text: str, own: bool, tz, now: datetime) -> list[str]:
    """The sentences that name their time only on another zone, with no zone
    or city that sched_agent can place: "2 PM my time" from them, "2 PM your
    time" from the owner (`own`), and each clock of a message that says it
    once for all of them ("Times are in my time zone")."""
    clauses = _clauses(text)
    aside = any(_FAR_ASIDE[own].fullmatch(p.rstrip(" .:!?")) for c in clauses for p in _cores(c)[1])
    return [c for c in clauses if (aside and _ANY_CLOCK.search(c) and not _NEAR_CLOCK[own].search(c) and not _placed(c, tz)) or (
        _our_clock(c, own, tz, now) is None and not all(_placed(m.group(), tz) for m, _ in _far_clocks(c, own, tz, now)))]


def says_yes_to_a_day(text: str) -> bool:
    """A sentence of theirs names a day or a clock and says yes: it answers
    an offer, also one whose times no code can place."""
    return any((_YES.search(c) or _AGREES.search(c)) and _cores(c)[0] and not _not_free(c) for c in _clauses(said(text)))


def off_our_clock(text: str, own: bool, tz, now: datetime, start: datetime | None = None) -> bool:
    """A sentence names its time (with `start`, that clock) on a zone that
    Tacitus cannot place: it means no time on the owner's clock."""
    return any(start is None or _says_clock(c, start) for c in _off_clock(text, own, tz, now))


def offer_words(text: str, own: bool, tz, now: datetime) -> str:
    """The words of a message that can offer a time: no sentence of
    _off_clock, and of two clocks the owner's (_our_clock)."""
    off = _off_clock(text, own, tz, now)
    for c in _clauses(text):
        kept = " " if c in off else _our_clock(c, own, tz, now) or c
        if kept != c:
            text = text.replace(c, kept, 1)
    return text


def on_our_clock(text: str, tz, now: datetime) -> str:
    """Their answer's words without the clocks on another zone: what is left
    names the times they can mean by the owner's clock."""
    for m, _ in reversed(_far_clocks(text, False, tz, now)):
        text = text[:m.start()] + " " + text[m.end():]
    return text


def as_ranges(text: str) -> str:
    """"Between 2 and 4 PM" and "2 till 4 PM" as the range the time reader
    knows ("2 - 4 PM")."""
    return _UNTIL.sub(r"\1 - ", _BETWEEN.sub(r"\1 - \2", text))


def starts_in(text: str) -> str:
    """The text with ranges for as_ranges and without the clocks that only
    limit a start ("after 3 PM", "until 2"): what is left names a start."""
    return _BOUND.sub(" ", as_ranges(text))


def limits(clause: str, now: datetime, tz, offered: list[dict] | None = None) -> list[dict]:
    """The dated limits a clause puts on a start ("Thu Dec 3 after 1 PM",
    "Tue Dec 1 until 2:30 PM"): {"start", "end"}, one of them None. With
    `offered` a weekday alone is a date too, as their_slots reads it, and
    a deadline ("reply by 5 PM Monday") is no limit."""
    def read(words: str) -> list[dict]:
        if offered is None:
            return _sts().times_in(words, today=now.astimezone(tz).date(), tz=tz)
        return [_moved(t, offered, tz) for t in _dated(words, now, tz)]

    text, out = as_ranges(re.sub(r"\bnoon\b", "12:00 PM", clause, flags=re.I)), []
    starts = read(_BOUND.sub(" ", text))
    for m in _BOUND.finditer(text):
        if offered is not None and re.match("by", m.group(), re.I):
            continue
        clock = re.search(_CLOCK_WORD, m.group(), re.I).group()
        for t in read(f"{_BOUND.sub(' ', text[:m.start()])} {clock} {_BOUND.sub(' ', text[m.end():])}"):
            if any(_same(t["start"], s["start"]) for s in starts):
                continue  # the start beside the limit ("Tuesday at 2 PM or Wednesday before noon")
            out.append({"start": None, "end": t["start"]} if _UPTO.search(m.group()) else {"start": t["start"], "end": None})
    return out


def other_limit(text: str, offered: list[dict], now: datetime, tz) -> bool:
    """Their answer names a day and a limit with no offered time inside it
    ("How about Thu Dec 3 after 1 PM?"): another time, that gives no start."""
    return any(not any(_inside(limit, o, tz) for o in offered) for c in _clauses(said(text)) if not _not_free(c)
               for limit in limits(c, now, tz))


def in_limits(text: str, offered: list[dict], now: datetime, tz) -> list[dict] | None:
    """The offered times inside a dated limit of the text, or None for a text
    with no such limit. One in a sentence that says no holds none."""
    found = [(c, limit) for c in _clauses(text) for limit in limits(c, now, tz)]
    return [_by_day(o) for o in offered
            if any(_inside(limit, o, tz) and not _not_free(c) for c, limit in found)] if found else None


def _inside(limit: dict, slot: dict, tz) -> bool:
    """A meeting at the time or in the window `slot` can keep a limit of
    limits(), on its day."""
    start, end = _dt(slot["start"]).astimezone(tz), _dt(slot.get("end") or "")
    first, last = _dt(limit["start"] or ""), _dt(limit["end"] or "")
    if (first or last).astimezone(tz).date() != start.date():
        return False
    return start + _least(start, end) <= last if last else first <= start or bool(end and first < end)


def _least(start: datetime, end: datetime | None) -> timedelta:
    """The shortest meeting an offered time stands for."""
    short = timedelta(minutes=DEFAULT_MINUTES)
    return min(end - start, short) if end else short


def _on_one_day(clause: str, offered: list[dict], now: datetime, tz) -> list[dict] | None:
    """The offered times a clause names, by a day, a clock or both: [] for
    none of them, several when it leaves more than one open. None for a
    clause that names several days.

    The clock is read on each offered date the day can mean, so an offer
    weeks away is found and a zone, a range or a window counts. A clock
    that only limits the start ("after 3 PM") takes a window by its day,
    with the part of it they left in `window["limited"]`, and never a single
    time; beside a clock that names the start it says nothing ("2 PM works,
    I must leave by 3"). A part of the day ("Tuesday morning") does the
    same, and names a time in it. A time that has passed counts only when
    no other is ahead."""
    words, dates = {m.group(1).lower() for m in _DAY_WORD.finditer(clause)}, _dates(clause)
    if len(words) > 1 or len(dates) > 1:
        return None
    if _DAYS.search(clause):
        return []
    on_day = []
    for o in offered:
        dt = _dt(o["start"])
        dt = dt.astimezone(tz) if dt else None
        if dt and _day_meant(clause, dt, now):
            on_day.append((dt, o))
    on_day = [(dt, o) for dt, o in on_day if (_dt(o.get("end") or "") or dt) >= now] or on_day
    rest = _no_day(clause)
    bound = _BOUND.search(rest)
    free = _BOUND.sub(" ", _BETWEEN.sub(" ", rest))
    if bound and _ANY_CLOCK.search(free):
        rest, bound = free, None
    upto = bound and _UPTO.search(rest[max(0, bound.start() - 8):bound.end()])
    rest = as_ranges(rest)
    rest = _LONE_HOUR.sub(r"\1 \2:00", re.sub(r"\bnoon\b", "12:00 PM", rest, flags=re.I))
    if not bound and not _ANY_CLOCK.search(rest) and not _acc()._RANGE.search(rest):
        part = _PART.search(rest)
        if _says_day(clause, now) is None:
            return []
        return [_by_day(o) for _, o in on_day] if not part else \
            [h for h in (_in_part(dt, o, part.group(1).lower(), tz) for dt, o in on_day) if h]
    if _TWO_CLOCKS.search(rest):
        return []
    hits: list[dict] = []
    for dt, o in on_day:
        read = _sts().times_in(f"{dt.strftime('%B')} {dt.day}, {dt.year} {rest}",
                               today=now.astimezone(tz).date(), tz=tz)
        if len(read) != 1:
            continue
        start, end = _dt(read[0]["start"]), _dt(read[0].get("end") or "")
        if bound:
            last = _dt(o.get("end") or "")
            if last and (dt <= start and end <= last if end else dt < start < last):
                hits.append(_limited(o, *((start, end) if end else (dt, start) if upto else (start, last))))
            elif end and start == dt and end - start <= timedelta(hours=1):
                hits.append(_sts()._taken(read[0], [o]))  # "between 2:15 and 2:45" is that meeting
            continue
        slot = _sts()._taken(read[0], [o])
        if slot is None and not end and not re.search(r"\d\s*[ap]\.?\s?m\b", rest, re.I) \
                and abs(start - dt) == timedelta(hours=12):
            slot = _by_day(o)  # "at 7" for an offered 7 PM
        if slot is not None:
            hits.append(slot)
    return hits


def _leaves_open(clause: str, offered: list[dict], now: datetime, tz) -> list[dict]:
    """The offered times inside the limit that the clause puts on the start
    of their day ("Tuesday after 2 PM" for an offered 2:15 PM), each marked
    `limit`. A bare hour up to 6 is one of the afternoon ("after 4"), as
    times_in reads it."""
    rest = re.sub(r"\bnoon\b", "12:00 PM", _no_day(clause), flags=re.I)
    bound, rest = _BOUND.search(rest), _OR_LATER.sub(r"\1:00", _LONE_HOUR.sub(r"\1 \2:00", as_ranges(rest)))
    out = []
    for o in offered if bound else ():
        dt = _dt(o["start"]).astimezone(tz)
        for t in _sts().times_in(f"{dt:%B} {dt.day}, {dt.year} {rest}", today=now.astimezone(tz).date(), tz=tz):
            start, end = _dt(t["start"]), _dt(t.get("end") or "")
            if _says_day(clause, dt) is not False and (
                    dt + _least(dt, _dt(o.get("end") or "")) <= start if _UPTO.search(bound.group()) else start <= dt and (not end or dt < end)):
                out.append(dict(_by_day(o), limit=True))
                break
    return out


def _limited(o: dict, first: datetime, last: datetime) -> dict:
    """An offered window taken by its day, with the start left from `first` to `last`."""
    hit = _by_day(o)
    if (first, last) != (_dt(o["start"]), _dt(o["end"])):
        hit["window"]["limited"] = [first.isoformat(), last.isoformat()]
    return hit


def _in_part(dt: datetime, o: dict, part: str, tz) -> dict | None:
    """The offered slot when it starts in that part of the day, the part of
    an offered window that lies in it, or None."""
    midnight, (a, b) = dt.replace(hour=0, minute=0, second=0, microsecond=0), _PART_HOURS[part]
    first, last = midnight.replace(hour=a), midnight.replace(hour=b) if b < 24 else midnight + timedelta(days=1)
    end = _dt(o.get("end") or "")
    if end is None:
        return _by_day(o) if first <= dt < last else None
    first, last = max(first, dt), min(last, end.astimezone(tz))
    return _limited(o, first, last) if first < last else None


def _by_day(o: dict) -> dict:
    """An offered slot taken as a whole: by its day, or by its own clock."""
    return {"start": o["start"], "end": o.get("end"), "named_end": False,
            "window": {"start": o["start"], "end": o.get("end")}}


def said(text: str) -> str:
    """The words of a message that can answer an offer: a day or a clock
    that names a thing goes ("the Tuesday draft"), and so does what stands
    under the sign-off of a message that named a time above it (a
    signature, a disclaimer), unless it names a clock or is a P.S."""
    text = _NAMES_A_THING.sub(r"\1", text or "")
    end = _acc()._SIGNED.search(text)
    if end and (_DAY_WORD.search(text[:end.start()]) or _ANY_CLOCK.search(text[:end.start()])) \
            and not re.search(r"\bp\.?\s?s\b", text[end.end():], re.I) and not _ANY_CLOCK.search(text[end.end():]):
        text = text[:end.start()]
    return text


def no_deadlines(text: str) -> str:
    """The text without the day and the clock by which they ask for a thing
    ("could you review the form by Friday at 5 PM?"): no time to meet."""
    for c in _clauses(text):
        text = text.replace(c, _DEADLINE.sub(lambda m: m.group()[:m.start("by") - m.start()], c))
    return text


def _settled(core: str) -> bool:
    """The words beside a time say yes, no, maybe or ask: the reading of it ends there."""
    return bool("?" in core or _YES.search(core) or _says_no(core) or _UNSURE.search(core))


def _cores(clause: str) -> tuple[list[str], list[str]]:
    """(the parts of a clause that name a day or a clock, each with the
    words that say what they do with it, and the pieces beside them)."""
    marks = [(0, 0)] + [m.span() for m in _PIECE.finditer(clause)] + [(len(clause), len(clause))]
    spans = [(a[1], b[0]) for a, b in zip(marks, marks[1:]) if clause[a[1]:b[0]].strip()]

    def timed(piece: str) -> bool:
        return bool(_DAY_WORD.search(piece) or _dates(piece) or _REL_DAY.search(piece) or _ANY_CLOCK.search(piece)
                    or _NTH.search(piece))

    cores, beside, i = [], [], 0
    while i < len(spans):
        a, b = spans[i]
        if not timed(clause[a:b]):
            beside.append(clause[a:b].strip())
            i += 1
            continue
        while i + 1 < len(spans) and b - a < 500 and not _settled(clause[a:b]):  # a list of hundreds is no answer
            c, d = spans[i + 1]
            refused = _DAY_WORD.search(clause[c:d]) and _DAY_WORD.search(clause[a:b]) and (
                _not_free(clause[c:d]) or _SAYS_NO.search(clause[c:d]))
            if refused or not (timed(clause[c:d]) or _GOES_ON.match(clause[c:d]) or _MONTH_ALONE.fullmatch(clause[a:b].strip())):
                break
            b, i = d, i + 1
        cores.append(clause[a:b].strip())
        i += 1
    return cores, beside


def _beside(core: str) -> list[str]:
    """The words of a core without its day, its clock and its part of the day."""
    rest = re.sub(rf"\bout of\b|{_CLOCK_WORD}", " ", _no_day(core), flags=re.I)
    return re.findall(r"[a-z][a-z'’]*", _PART.sub(" ", rest).lower().replace("’", "'"))


def _bare(core: str) -> bool:
    """Little else than the time stands there, with no word that says yes
    to it ("Tue Dec 1 at 2 PM please"): that takes it as well."""
    return not _FILLS.search(core) and all(w in _BESIDE_A_TIME for w in _beside(core))


def _undone(text: str, clause: str, core: str, own: bool, *, day: datetime | None = None) -> str:
    """What beside `core` (a yes to a time, or to the one time offered)
    takes it back: "no", "clock" (their zone), "asks", "if" (a condition, a
    maybe, a look at the calendar first), "how" (it stands for one way to
    meet, "only on Zoom") or "". A word about anything else
    does not count: a question about the room, a day they cannot do, an
    apology."""
    sentences = re.split(r"\n+|(?<=[.!?;])\s+(?=[A-Z])", text)
    sentence = next((s for s in sentences if clause in s), clause)
    bare, found = not _YES.search(core), ""
    for c in _clauses(text):
        cores, beside = _cores(c)
        for p in cores + beside:
            if p == core:
                continue
            word = p.rstrip(" .:!?")
            timed = p in cores
            if _FAR_ASIDE[own].fullmatch(word):
                return "clock"
            if timed and day is not None and _says_day(p, day) and not _ANY_CLOCK.search(p) and _not_free(p):
                return "no"
            if not timed and _TAKES_BACK.search(_NOT_A_NO.sub(" ", word)):
                return "no"
            if bare and _ASKS_BACK.match(p):
                return "asks"
            condition = re.match(rf"(?:(?:and|but)\s+)?(only\s+|that(?:['’]s|\s+is)\s+)?({_CONDITION})\b", p, re.I)
            if condition and not _POLITE_IF.match(p) and (p in sentence or condition.group(1) or not re.match(
                    r"if|when|once", condition.group(2), re.I)):
                found = "if"
            if _CHECKS.search(p) or _MAYBE_ALONE.fullmatch(word):
                found = "if"
            if _ONLY_HOW.match(p) and (p in sentence or word in [s.strip(" .!") for s in sentences]):  # or a sentence of its own
                found = found or "how"
    return found or ("if" if _WOULD_BUT.search(text[max(0, text.find(clause)):]) else "")


def _doubt(text: str, clause: str, core: str, own: bool, *, day: datetime | None = None) -> str:
    """Why `core`, the words with the time, is no plain yes ("no", "asks",
    "clock", "if", "how"), or "". Its own words count first, then the rest of the
    message (_undone)."""
    if _says_no(core) or _BUSY_LABEL.search(clause.partition(core)[0]):
        return "no"
    if "?" in core or (_ASKING.match(core) and "?" in clause):
        return "asks"
    why = _undone(text, clause, core, own, day=day)
    if not why and not _YES.search(core) and not _bare(core):
        return "no"  # what else stands beside the time may fill it
    return why if why and why != "how" else "if" if _UNSURE.search(core) else why or ("how" if _YES_ONLY_HOW.search(core) else "")


def _takes(text: str, clause: str, offered: list[dict], now: datetime, tz, *,
           own: bool = False) -> tuple[list[dict], bool, str]:
    """The one rule for a clause that names a day or a clock: (the offered
    times it takes, whether it or another sentence names another time
    instead, why it takes none). Each part that names a time is read with
    its own words, so a word about something else beside it undoes no yes.
    A part takes none when it says no, asks, sets a condition, is a maybe,
    only limits the start of a single time, or names its time on a zone
    that is not the owner's (`own`: the owner writes it). "Tuesday or
    Wednesday works" takes both; when one of them is no offered time, or a
    limit or a clock can belong to either day, it says "several". A time it takes for
    one way to meet only ("only on Zoom") is read, and _answers doubts it."""
    clause = _COMPARED.sub(" ", clause)
    cores, beside = _cores(clause)
    out: list[dict] = []
    other, why = False, ""
    for core in cores:
        day = next((dt for o in offered for dt in (_dt(o["start"]).astimezone(tz),) if _says_day(core, dt)), None)
        doubt = _doubt(text, clause, core, own, day=day)
        plain = _our_clock(core, own, tz, now)
        if doubt not in ("", "how") or plain is None:
            why = why or doubt or "clock"
            continue
        if not _ANY_CLOCK.search(plain):
            # "Tuesday works, after 2 is best": the hours stand beside the day.
            for p in [c for c in cores if c != core and not _DAY_WORD.search(c) and not _dates(c)] + beside:
                if _ANY_CLOCK.search(p) or _BOUND.search(p) or _PART.search(p) or \
                        (not _dates(plain) and (_WEEK.search(p) or _WHICH_DAY.search(p) or _LONE_MONTH.search(p))):
                    if _not_free(p) or _SAYS_NO.search(p):
                        why = why or "if"
                    plain += ", " + p
            if why:
                continue
        hits = _on_one_day(plain, offered, now, tz)
        if hits is not None:
            other = other or (not hits and bool(_ANY_CLOCK.search(plain)) and _says_day(plain, now) is not None)
        else:
            dated = _dated(plain, now, tz)
            slots = [_sts()._taken(t, offered) for t in dated] if dated else \
                [_by_day(o) for o in offered for dt in (_dt(o["start"]).astimezone(tz),)
                 if _says_day(plain, dt) and _says_clock(plain, dt) is not False]
            if re.search(r"\b(?:or|both|either)\b", plain, re.I) and (
                    len(slots) < 2 or None in slots or _PART.search(plain)):
                why = why or "several"  # the one time it takes of the days it names is not clear
                continue
            hits, other = [h for h in slots if h], other or None in slots
        for h in hits:
            if _counters(text, core, h, tz) and not (h.get("end") and not _ANY_CLOCK.search(plain)):
                other = True
            elif not any(_same(h["start"], p["start"]) for p in out):
                out.append(h)
    return out, other, "" if out else why


def _named_in(core: str, slot: dict, now: datetime, tz) -> bool:
    """`core` names the slot's time, with its date or by the clock alone."""
    start, day = _dt(slot["start"]).astimezone(tz), now.astimezone(tz).date()
    read = _sts().times_in(core, today=day, tz=tz)
    if _says_day(core, start) is not False:
        read += _sts().times_in(f"{start:%B} {start.day}, {start.year} {_no_day(core)}", today=day, tz=tz)
    return any(_same(t["start"], slot["start"]) for t in read)


def stands(text: str, slot: dict, offered: list[dict], now: datetime, tz) -> bool:
    """Every part of their answer that names the offered time `slot` takes
    it (_takes), and one does. The time needs no word that says yes ("Tue
    Dec 1 at 2 PM, thanks!"), but then nothing else may stand beside it
    that fills it (_bare)."""
    text, took = said(text), False
    for c in _clauses(text):
        c = _COMPARED.sub(" ", c)
        named = [core for core in _cores(c)[0] if _named_in(core, slot, now, tz)]
        if not named:
            continue
        if not any(_same(h["start"], slot["start"]) for h in _takes(text, c, offered, now, tz)[0]) or any(
                _doubt(text, c, core, False) for core in named):
            return False
        took = True
    return took


def yields(text: str, slot: dict, now: datetime, tz) -> bool:
    """Their answer names the offered time `slot` and doubts it only by a
    condition, a maybe or a part of the day, so the owner's plain yes
    settles it. A no, a question, another clock or another time does not
    yield."""
    text, start = said(text), _dt(slot["start"]).astimezone(tz)
    for c in _clauses(text):
        c = _COMPARED.sub(" ", c)
        for core in _cores(c)[0]:
            if _says_day(core, start) is False:
                continue
            if _doubt(text, c, core, False) not in ("", "if", "how") or _our_clock(core, False, tz, now) is None \
                    or _counters(text, core, slot, tz):
                return False
    return True


def refuses(text: str, slot: dict, now: datetime, tz) -> bool:
    """Their answer says no to the offered time `slot` by its day or its
    clock ("Tuesday does not work"): no record of it makes that a yes."""
    return any(_says_no(core) and _named_of(core, [slot], now, tz)
               for c in _clauses(said(text)) for core in _cores(_COMPARED.sub(" ", c))[0])


def hour_open(text: str, slot: dict, now: datetime, tz) -> bool:
    """Their answer refuses `slot` or every time ("Neither works"), or says
    of its hour a thing that is no yes ("Tuesday works great. 2:15 PM is
    impossible."). A place beside the hour says nothing of it ("2:15 PM in
    my office")."""
    start, text = _dt(slot["start"]).astimezone(tz), said(text)
    parts = [p for c in _clauses(text) for p in re.split(r"(?<=[.!?;])\s+(?=\d)", c)]
    return refuses(text, slot, now, tz) or any(
        _SAYS_OF_IT.match(p) and _says_clock(p, start)
        and not (_YES.search(p) or _SETS.search(p) or _bare(p)) for p in parts) or any(
        _TAKES_BACK.search(_NOT_A_NO.sub(" ", p.rstrip(" .:!?"))) for c in _clauses(text) for p in _cores(c)[1])


def _counters(text: str, core: str, slot: dict, tz) -> bool:
    """Another part of the message prefers a clock or a day that is not the
    one taken ("3 PM would be better", "a bit later is easier"). A yes to
    another day is read on its own."""
    start = _dt(slot["start"]).astimezone(tz)
    for c in _clauses(text):
        cores, beside = _cores(_COMPARED.sub(" ", c))
        for p in cores + beside:
            p = _DEADLINE.sub(" ", p)
            if p == core or _not_free(p) or (slot.get("end") and _BOUND.search(p) and not _ANY_CLOCK.search(_BOUND.sub(" ", p))):
                continue  # a limit on the start in a window is no other time
            day, clock = _says_day(p, start), _says_clock(p, start)
            if (day is None and clock is None and _shifts(p, start)) or (_PREFERS.search(p) and False in (day, clock)) or (
                    _YES.search(p) and day is not False and _says_clock(_BOUND.sub(" ", p), start) is False):
                return True
    return False


def _slot_dict(start: datetime, end: datetime | None) -> dict:
    return {"start": start.isoformat(), "end": end.isoformat() if end else None}


def _dedupe(slots: list[dict]) -> list[dict]:
    out: list[dict] = []
    for s in slots:
        hit = next((o for o in out if _same(o["start"], s["start"])), None)
        if hit is None:
            out.append(dict(s))
        elif not hit.get("end") and s.get("end"):
            hit["end"] = s["end"]
    return out


def _dated(text: str, now: datetime, tz) -> list[dict]:
    """Every dated time a text names (sched_agent's reading and
    offer_check's, which also reads a weekday alone), deduplicated.
    offer_check knows no zones, so it gets no clock on another one."""
    text = _each_zone(text, tz, now)
    out = [dict(t) for t in _sts().times_in(text, today=now.astimezone(tz).date(), tz=tz)]
    for c in reversed(_off_zone(text, tz, now)):
        text = text[:c.start()] + " " + text[c.end():]
    try:
        out += [_slot_dict(s, e) for s, e in _oc().dated_slots(text, now)]
    except Exception:
        pass
    return _dedupe([s for s in out if (_dt(s["start"]) or now) >= now - timedelta(hours=1)])


# ── the thread ────────────────────────────────────────────────────────

def _theirs(msgs: list[dict], user: set) -> int | None:
    """The index (in thread order) of their latest message: not the owner's,
    not a draft, not a meeting response."""
    sts = _sts()
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        if m.get("is_draft") or m.get("isDraft") or sts._own(m, user):
            continue
        if _CALENDAR_RESPONSE.match(str(m.get("subject") or "")):
            continue
        return i
    return None


def their_slots(m: dict, tz, record: dict | None = None, offered: list[dict] = ()) -> list[dict]:
    """The times their message offers: the code readings of its own words,
    else the remote record's (proposes-times) for that message. A weekday
    alone means the date the owner `offered` on it ("Tuesday at 3 PM would
    be better"), however far ahead. A time on their own clock is none
    (offer_words), and the record cannot place it either. A clock that only
    limits the start ("after 3 PM") is none (starts_in), in the record too."""
    sts = _sts()
    sent = _dt(sts._when(m))
    sent = _aware(sent, timezone.utc) if sent else datetime.now(timezone.utc)
    text = sts._text(m)
    words = offer_words(text, False, tz, sent)
    out = _dated(starts_in(words), sent, tz)
    if not (_dates(text) or _REL_DAY.search(text) or _WEEK.search(text)):
        out = [_moved(s, offered, tz) for s in out]
    rec = record or {}
    if not out and words == text and not _BOUND.search(text) and str(rec.get("scheduling") or "") == "proposes-times" and _record_is(rec, m):
        for t in rec.get("offered_times") or []:
            d = _dt(t)
            if d is not None and "T" in str(t):
                out.append(_slot_dict(_aware(d, tz), None))
    return _dedupe(out)


def _moved(slot: dict, offered: list[dict], tz) -> dict:
    """The slot on the one offered date that has its weekday, if any."""
    start, end = _dt(slot["start"]).astimezone(tz), _dt(slot.get("end") or "")
    days = {d.date() for o in offered for d in (_dt(o["start"]).astimezone(tz),) if d.weekday() == start.weekday()}
    if len(days) != 1:
        return slot
    by = days.pop() - start.date()
    return dict(slot, start=(start + by).isoformat(), end=(end.astimezone(tz) + by).isoformat() if end else None)


def _record_is(rec: dict, m: dict) -> bool:
    """The record's latest message from them is this one (same minute)."""
    a, b = str(rec.get("last_inbound") or "")[:16], str(_sts()._when(m) or "")[:16]
    return bool(a and a == b)


def _named_of(clause: str, offered: list[dict], now: datetime, tz) -> list[dict]:
    """The offered times whose day and clock a clause can mean, or that lie
    inside its limit; of an offered window the start it names in it, else
    the window."""
    out = []
    limit = _BOUND.search(clause) and not _ANY_CLOCK.search(_BOUND.sub(" ", clause))
    for o in offered:
        dt = _dt(o["start"]).astimezone(tz)
        if _says_day(clause, dt) is False:
            continue
        if o.get("end") and not limit and _ANY_CLOCK.search(clause):
            out += _on_one_day(clause, [o], now, tz) or []
        elif o.get("end") or (_leaves_open(clause, [o], now, tz) if limit else _says_clock(clause, dt) is not False):
            out.append(_by_day(o))
    return out


def _answers(text: str, offered: list[dict], now: datetime, tz, own: bool) -> dict:
    """What each sentence of an answer does with the offered times: the
    `picks` it takes, the `doubts` it names, or leaves inside a limit
    ("Tuesday after 2 PM works"), and does not take, how many `others` it
    names (`instead`: it says yes to one, a condition beside it or not),
    whether it leaves `several` days open, whether a yes names no time
    (`alone`), and whether any dated time is `named`."""
    out: dict = {"picks": [], "doubts": [], "others": 0, "instead": False, "several": False, "alone": False, "named": False}
    parts = [(c, *_cores(_COMPARED.sub(" ", c))) for c in _clauses(text)]

    every = False  # a yes to all the times ("Either works for me")

    def agrees(i: int, core: str) -> bool:
        """A "yes" with nothing else beside it says yes to the core, which
        holds a time alone: at its start, in the words of its sentence on
        either side, or in the sentence before it."""
        lead = _AGREES.match(core)
        if set(_beside(core[lead.end():] if lead else core)) - _JOINS:
            return False
        before, _, after = _COMPARED.sub(" ", parts[i][0]).partition(core)
        if not before.strip() and i and not lead and not (i > 1 and parts[i - 2][0].endswith("?")):
            before = parts[i - 1][0]
        sides = [w for w in (before.strip(), after.strip(" .,!")) if w]
        return bool((lead or any(map(_SAYS_YES.fullmatch, sides)))
                    and all(_SAYS_YES.fullmatch(w) or _YES.search(w) or not set(_beside(w)) - _JOINS for w in sides))

    for i, (c, cores, beside) in enumerate(parts):
        dated = [t for core in cores for t in (_dated(core, now, tz) if not _not_free(core) else [])]
        out["named"] = out["named"] or bool(dated)
        every = every or any(
            _ALL_OF_THEM.search(p) and (_YES.search(p) or _FREE.search(p)) and not (
                "?" in p or _says_no(p) or _UNSURE.search(p) or _undone(text, c, p, own)) for p in beside)
        if not cores:
            yes = next((p for p in beside if _YES.search(p)), None)
            plain = bool(yes and not _PART.search(c) and not _doubt(text, c, yes, own))
            # "Tuesday at 4 PM works. That works for me.": the yes is to the hour before it
            out["alone"] = out["alone"] or (plain and not out["instead"])
            continue
        yes = [core for core in cores if not _not_free(core) and (_YES.search(core) or agrees(i, core))]
        if not yes:
            # a time it names elsewhere that they did not offer is a counter
            out["others"] += sum(1 for t in dated if _sts()._taken(t, offered) is None)
            continue
        hits, other, why = _takes(text, c, offered, now, tz, own=own)
        inside = _leaves_open(c, offered, now, tz) if not hits else []
        other = other and not inside
        out["others"] += other
        out["instead"] = out["instead"] or (why in ("", "if") and any(
            (_ANY_CLOCK.search(core) or _BOUND.search(core)) and not _named_of(core, offered, now, tz)
            and (_SUITS.search(core) or not _YES.search(core)) for core in yes))
        out["several"] = out["several"] or why == "several"
        if (hits or inside) and any(_doubt(text, c, core, own) == "how" for core in yes):
            out["doubts"] += [dict(h, how=True) for h in hits or inside]
            continue
        if not hits and why not in ("asks", "several"):
            out["doubts"] += inside if inside and not why else \
                [_by_day(o) for o in inside] + ([h for core in yes for h in _named_of(core, offered, now, tz)]
                                                or _named_of(c, offered, now, tz)
                                                # "Wednesday works. 2:15 PM is hard.": a yes to the day, a no to a clock
                                                or [_by_day(o) for o in offered if why == "no" and
                                                    _says_day(c, _dt(o["start"]).astimezone(tz))])
        out["picks"] += [h for h in hits if not any(_same(h["start"], p["start"]) for p in out["picks"])]
    if every and not own and len(offered) > 1 and not out["picks"]:
        out["picks"] = [dict(_by_day(o), all=True) for o in offered]  # else "Both work. Let's do Tuesday." has its pick
    # A window it names a start in adds no other time.
    named = [h["window"]["start"] for h in out["picks"] + out["doubts"] if h.get("window") and not _same(h["start"], h["window"]["start"])]
    out["doubts"] = [d for d in out["doubts"] if not any(_same(d["start"], n) for n in named)]
    return out


def _took(text: str, offered: list[dict], now: datetime, tz, *, own: bool = True) -> tuple[str, dict | None]:
    """What an answer's own words do with the offered times: ("took",
    the slot), ("unsure", the offered time it says yes to in words that do
    not let it stand), or ("several" | "other" | "none", None). `own`: the
    owner writes it, to their offer; his yes that names no day and no time
    takes the one time offered."""
    a = _answers(said(text), offered, now, tz, own)
    if a["others"]:
        return "instead" if a["instead"] and not (own or a["picks"] or a["alone"]) else "other", None
    if len(_open_times(a)) > 1 or (a["several"] and not a["picks"]):
        return "several", None
    if a["picks"]:
        return "took", a["picks"][0]
    if own and a["alone"] and not a["named"] and len(offered) == 1:
        return "took", _by_day(offered[0])
    if not a["doubts"] and a["instead"]:
        return "instead", None
    if len(_dedupe(a["doubts"])) != 1:
        return "none", None
    return "unsure", dict(a["doubts"][0], limit=all(d.get("limit") and not d.get("how") for d in a["doubts"]))


def _open_times(a: dict) -> list[dict]:
    """The offered times an answer (_answers) takes, and the ones it says
    yes to inside a limit or for one way to meet ("Tuesday works. Wednesday
    after 10 AM works too."). When it takes none, the times it is not sure
    of are open."""
    return _dedupe(a["picks"] + [d for d in a["doubts"] if not a["picks"] or d.get("limit") or d.get("how")])


def open_times(text: str, offered: list[dict], now: datetime, tz) -> list[dict]:
    """Every offered time their answer says yes to ("Tue Dec 1 at 2 PM
    works. So does Wednesday.")."""
    return _open_times(_answers(said(text), offered, now, tz, False))


def taken(text: str, offered: list[dict], now: datetime, tz) -> tuple[str, dict | None]:
    """What their answer's own words do with the owner's offer, read the way
    a confirming reply is read (_took): ("took", the slot) for a day or a
    clock only one offered time has, in a sentence that says yes and asks
    nothing; ("unsure", the slot) when that yes has a condition, a limit or
    a clock on another zone (its `limit` says that a limit with the time
    inside it is the only doubt); ("instead", None) when it says yes to a clock
    he did not offer ("Tuesday after 3 PM works"); else (another word,
    None). A yes that names no day and no time takes nothing ("Sounds good"
    says yes to something, not to a time). sched_thread_state asks when no offered date and clock in
    the answer stands ("Wednesday works")."""
    return _took(text, offered, now, tz, own=False)


def _named_days(msgs: list[dict], tz, now: datetime) -> dict[date, bool]:
    """The dates from today on that the thread's messages name, each with
    whether a clock stands in its sentence."""
    from sched_agent import _resolve_year
    out: dict[date, bool] = {}
    for m in msgs:
        sent = _aware(_dt(_sts()._when(m)) or now, timezone.utc).astimezone(tz).date()
        for c in _clauses(_sts()._text(m)):
            nths = set() if _dates(c) else {int(m[2]) for m in _WEEKDAY_NTH.finditer(c)}
            ahead = [d for d in (sent + timedelta(days=n) for n in range(31)) if d.day in nths]
            for d in [_resolve_year(*md, None, sent) for md in _dates(c)] + ahead:
                if d and d >= now.astimezone(tz).date():
                    out[d] = out.get(d, False) or bool(_ANY_CLOCK.search(c))
    return out


def _another_day(c: str, dated: list[dict], days: dict[date, bool], tz) -> bool:
    """Whether the date a weekday alone gives this sentence may be the wrong
    one: the sentence says another day of the month ("Tuesday the 1st"), or
    the thread names (`days`) another date on that weekday, or gives a clock
    to another date and does not name this one."""
    on = {_dt(t["start"]).astimezone(tz).date() for t in dated}
    if {int(m[2]) for m in _WEEKDAY_NTH.finditer(c)} - {d.day for d in on}:
        return True
    weekdays = {d.weekday() for d in on}
    return any(d not in on and (d.weekday() in weekdays or (timed and not on & set(days)))
               for d, timed in days.items())


def _set(text: str, now: datetime, tz, offered: list[dict] = (), days: dict[date, bool] | None = None,
         limited: list[dict] = ()) -> dict | None:
    """The one time the reply itself sets, or None: its own words name
    exactly one dated time, in a sentence that is no question, and that
    sentence sets it ("let's", "see you", "is confirmed"), or the reply says
    the owner sends the invite. A plain "works" or "great" beside a time
    the reply only mentions is not enough. "Tuesday at 2" means the time
    the owner offered on a Tuesday (`offered`), however far ahead. With no
    such time, a weekday alone is no date when the thread (`days`,
    _named_days) points at another (_another_day). An hour inside the
    limit they set (`limited`, of limits()) is on the day of that limit,
    and there a plain yes sets it."""
    he_sends = bool(_HE_SENDS.search(text))
    found: list[dict] = []
    setting = False
    for c in _clauses(text):
        dated = _on_one_day(c, list(offered), now, tz) if offered and _ANY_CLOCK.search(c) else None
        if not dated:
            dated = _dated(c, now, tz)
            for limit in limited:
                day = _dt(limit["start"] or limit["end"]).astimezone(tz)
                near = [_moved(t, [{"start": day.isoformat()}], tz) for t in dated] if _day_meant(c, day, now) else []
                if near and all(_inside(limit, t, tz) for t in near):
                    dated = near
                    setting = setting or bool(_YES.search(c))
            if dated and not _dates(c) and _another_day(c, dated, days or {}, tz):
                return None
        if not dated:
            continue
        c = _our_clock(c, True, tz, now)
        if c is None or "?" in c or _not_free(c):
            return None
        found += dated
        weekday = _DATE_ON.search(c)
        if weekday and not all(f"{_dt(t['start']).astimezone(tz):%a}".lower() == weekday.group(1).lower() for t in dated):
            return None  # "Wed Dec 1" when December 1 is a Tuesday
        setting = setting or bool(_SETS.search(_SEES.sub(" ", c)))
    found = _dedupe(found)
    if len(found) != 1 or not (setting or he_sends):
        return None
    t = found[0]
    return {"start": t["start"], "end": t.get("end"), "named_end": bool(t.get("end")), "window": {}}


def _agreed(own: str, slot: dict, their_text: str, stated: int | None, now: datetime, tz) -> tuple[dict | None, str]:
    """(the slot, "") as the owner's own reply leaves the time they took, or
    (None, why). They named a start: the reply may name that one and no
    other. They took a window (longer than the `stated` meeting, or with a
    limit on the start): a start the reply names in what they left is the
    start; a limit with no start named leaves it open."""
    sts, acc = _sts(), _acc()
    start, end = _dt(slot["start"]).astimezone(tz), _dt(slot.get("end") or "")
    limited = (slot.get("window") or {}).get("limited")
    left = [_dt(t) for t in limited] if limited else None
    if not left and end and stated and end - start > timedelta(minutes=stated) and not acc.names_start(
            their_text, {"start": slot["start"], "end": slot["end"], "minutes": stated, "timezone": str(tz)}):
        left = [start, end]
        # "Tuesday works. After 2 PM would be ideal.": a limit in another sentence
        limited = any(_BOUND.search(c) and _says_day(c, start) is not False for c in _clauses(their_text))
    named: list[dict] = []
    for c in _clauses(own):
        c = _our_clock(c, True, tz, now)
        if c is None:
            return None, "The reply names a time on another clock."
        no_day = _says_day(c, start) is None
        if no_day and not (_ANY_CLOCK.search(c) and (left or _YES.search(c))):
            continue
        hits = _on_one_day(_COMPARED.sub(" ", c), [slot], now, tz)
        if hits and (hits[0].get("window") or {}).get("limited"):
            if left and _YES.search(c):
                return None, "The reply limits the start and does not name it."
        elif hits:
            named += hits if _ANY_CLOCK.search(c) or acc._RANGE.search(c) else []
        elif no_day:
            if not _BOUND.search(c):
                return None, "The reply names another time."
        else:
            sets = _SETS.search(_SEES.sub(" ", c))
            dated = _dated(c, now, tz)
            if not dated and sets and not sets.group().lower().endswith("send") and \
                    _says_day(" ".join(c[c.find(sets.group()):].split()[:4]), start) is False:
                return None, "The reply names another day."  # "See you Wednesday!"
            for t in dated:
                hit = {"start": slot["start"]} if _same(t["start"], slot["start"]) else sts._taken(t, [slot])
                if hit is None:
                    return None, "The reply names another time."
                named.append(hit)
    named = _dedupe(named)
    if not named or (len(named) == 1 and not limited and _same(named[0]["start"], slot["start"])):
        return (None, "They limited the start, and the reply does not name it.") if limited else (slot, "")
    first, last = _dt(named[0]["start"]), _dt(named[0].get("end") or "") if named[0].get("named_end") else None
    if len(named) > 1 or not left or not left[0] <= first < left[1] or \
            (last or first + timedelta(minutes=stated or 0)) > left[1]:
        return None, "The reply names another time."
    return {"start": named[0]["start"], "end": last.isoformat() if last else None, "named_end": bool(last),
            "window": {"start": left[0].isoformat(), "end": left[1].isoformat()}}, ""


def _another_hour(text: str, slot: dict, offered: list[dict], day: datetime | None, now: datetime, tz) -> bool:
    """Their answer gives a clock that is no offered time, or no start of
    `slot` in its window, or puts one on another zone, in words that do not
    refuse it ("Tuesday at 4 works", "Tuesday at 2:15 PM my time"). A limit
    with an offered time inside it gives none. With `day`, only a clock that
    can be on it counts."""
    def offers(core: str, o: dict) -> bool:
        return bool(_leaves_open(core, [o], now, tz)) if o.get("end") and _BOUND.search(core) else \
            any(not o.get("end") or _same(h["start"], slot["start"]) for h in _named_of(core, [o], now, tz))

    for c in _clauses(no_deadlines(said(text))):
        for core in _cores(_COMPARED.sub(" ", c))[0]:
            if not (_ANY_CLOCK.search(core) or _BOUND.search(core)) or (day and _says_day(core, day) is False) or _says_no(core):
                continue
            if _our_clock(core, False, tz, now) is None:
                return True
            if not any(offers(core, o) for o in offered):
                return True
    return False


def _shifts(clause: str, start: datetime) -> bool:
    """The clause moves the meeting to a bare hour or another time ("How
    about 4?", "a bit later is better"), and not to the hour of `start`."""
    m = _SHIFT.search(clause)
    return bool(m) and (m["hour"] or "") not in {str(h) for h in (start.hour % 12 or 12, start.hour) if not start.minute}


def asks_another_hour(text: str, offered: list[dict], now: datetime, tz) -> bool:
    """Their answer says yes to an offered day or clock and asks for another
    hour ("Tuesday works. How about 3?", "2:15 PM works, but 3 PM is better"),
    or says yes to the offered clock on another zone ("Tuesday at 2:15 PM ET works")."""
    parts = [p for c in _clauses(text) for pieces in _cores(c) for p in pieces]
    for start in (_dt(o["start"]).astimezone(tz) for o in offered):
        yes = [p for p in parts if "?" not in p and _YES.search(p) and not _says_no(p)
               and {_says_day(p, start), _says_clock(p, start)} in ({True}, {True, None})]
        if any(_says_clock(c.group(), start) for p in yes for c in _off_zone(p, tz, now)):
            return True
        if yes and any(q not in yes and (_shifts(q, start) or (_PREFERS.search(q.replace("?", "")) and _says_clock(q, start) is False)) for q in parts):
            return True
    return False


def another_hour(text: str, slot: dict, offered: list[dict], now: datetime, tz) -> bool:
    """Their answer names an hour that is no offered time ("4 PM works",
    "2:15 PM works, but 4 is better"), or sets another day and says yes to
    none of the slot's ("Let's do Wednesday."): no record of `slot` makes
    it a plain yes. Beside a yes to the slot's day or to no time at all ("That works!
    Thursday at 3 PM works for the lab tour too."), only an hour that can be
    on that day counts. Beside a yes to its clock, a question that prefers
    no hour ("Is the building open at 2 PM?") counts for none. The slot's
    own time on another zone's clock is no other hour."""
    text, start = said(text), _dt(slot["start"]).astimezone(tz)
    clauses = [c for c in _clauses(text) if not (_off_zone(c, tz, now) and _named_in(c, slot, now, tz))]
    if any(_YES.search(c) and _says_clock(c, start) and "?" not in c and not _says_no(c) for c in clauses):
        clauses = [c for c in clauses if "?" not in c or _shifts(c, start) or _PREFERS.search(c.replace("?", " "))]
    if any(_shifts(c, start) and not _ANY_CLOCK.search(c) for c in clauses):
        return True
    a = _answers(text, offered, now, tz, False)
    to_day = a["alone"] or any(_same(p["start"], slot["start"]) for p in a["picks"])
    if not to_day and any(_says_day(core, start) is False and not _not_free(core) and any(
            s and not s.group().lower().endswith("send") for s in (_SUITS.search(core), _PREFERS.search(core), _SETS.search(core)))
            for c in clauses for core in _cores(c)[0]):
        return True  # "Let's do Wednesday."
    return _another_hour("\n".join(clauses), slot, offered, start if to_day else None, now, tz)


def _settles(own: str, their_text: str, doubted: list[dict], offered: list[dict], now: datetime,
             tz) -> tuple[dict | None, str]:
    """(the slot, "") when the owner's reply settles an answer that left a
    doubt on his offered time, or (None, why). He names one of his offered
    times and says yes to it; or his yes names none, and their only doubt
    was a condition, a maybe or a part of the day (yields). A plain yes
    under a no, a question or a time on their clock settles nothing. With
    no clock of his own time in his words, a yes to the day takes no time
    that their answer refuses, none beside another hour they give
    (_another_hour) and none on a day beside the limit they set."""
    what, slot = _took(own, offered, now, tz)
    if what == "none" and len(doubted) == 1 and yields(their_text, doubted[0], now, tz):
        what, slot = _took(own, doubted, now, tz)
    if what != "took":
        return None, "Their answer was not a plain yes, and the reply does not settle the time."
    if (slot.get("window") or {}).get("limited"):
        return None, "The reply limits the start and does not name it."
    if _names_clock(own, slot, tz):
        return slot, ""
    # "See you Tuesday" means the start they named in his window.
    slot = next((_by_day(d) for d in doubted if _same((d.get("window") or d)["start"], (slot.get("window") or slot)["start"])), slot)
    start = _dt(slot["start"]).astimezone(tz)
    if hour_open(their_text, slot, now, tz):
        return None, "Their answer says yes to the day and not to that time."
    if all(d.get("limit") and not _same(d["start"], slot["start"]) for d in doubted):
        return None, "Their answer is about another day."
    if _another_hour(their_text, slot, offered, start if any(_says_day(c, start) for c in _clauses(own)) else None, now, tz):
        return None, "Their answer gives another hour, and the reply does not say which one."
    return slot, ""


def _names_clock(own: str, slot: dict, tz) -> bool:
    """The owner's words name the clock of the slot's start."""
    return any(_says_clock(c, _dt(slot["start"]).astimezone(tz)) for c in _clauses(own))


def _length(slot: dict, start: datetime, texts: list[str], default: int, tz) -> int:
    """The meeting's minutes: the end named with the time taken; else the
    offered window, cut to a length the texts state; else that length;
    else the default."""
    stated = None
    for t in texts:
        stated = stated or _acc().stated_minutes(t or "")
    end = _dt(slot.get("end") or "")
    window = slot.get("window") or {}
    if slot.get("named_end") and end is not None:
        return int((_aware(end, tz) - start).total_seconds() // 60)
    w_end = _dt(window.get("end") or "") if window.get("end") else None
    if w_end is not None:
        length = int((_aware(w_end, tz) - start).total_seconds() // 60)
        return stated if stated and length > stated else length
    return stated or default


def plan(draft: dict, thread: dict, ctx: dict, *, record: dict | None = None,
         now: datetime | None = None) -> dict:
    """{"event", "when", "case", "names", "their_text"} for a reply that
    confirms a meeting time, else {"why"}. `draft` is the reply as it went
    ({"to", "subject", "text"}: its own words), `thread` the owner's read of
    the conversation (get-conversation), `ctx` sched_acceptance.context(),
    `record` the thread's remote record (mail_privacy.thread_brief)."""
    sts, acc = _sts(), _acc()
    tz = ZoneInfo(ctx.get("tz") or "UTC")
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    user = {str(a).lower() for a in ctx.get("addrs") or ()}
    own = own_words(draft.get("text") or "")
    if acc._HEDGE.search(own):
        return {"why": "The reply is not a plain yes."}
    if _ASKS_THEM.search(own):
        return {"why": "The reply asks them for the invite."}
    msgs = [m for m in sts.thread_order(thread.get("messages") or []) if isinstance(m, dict)]
    i = _theirs(msgs, user)
    if any(_CALENDAR_RESPONSE.match(str(x.get("subject") or "")) for x in (msgs[i + 1:] if i is not None else msgs)):
        return {"why": "A meeting response came after their message: an invite exists."}
    m = msgs[i] if i is not None else {}
    their_text = sts._text(m) if m else ""
    rec = record or {}
    a = sts.analyze(msgs[:i + 1], user, tz=tz) if m else {}
    slot, case, offer_text = None, "", ""
    unsure = a.get("unsure") or {}
    if not m:
        slot = _set(own, now, tz, days=_named_days(msgs, tz, now))
        if slot is None:
            return {"why": "No message from them, and the reply sets no one time."}
        case = "set"
    elif a.get("state") == "accepted" and a.get("inbound_index") == i:
        slot, case = a["accepted"], "agreed"
    elif unsure.get("index") == i:
        # Their answer to his offer left a doubt: his own words settle it.
        offer_text = sts._text(msgs[unsure["offer_index"]])
        slot, why = _settles(own, their_text, unsure["slots"], a["offered"], now, tz)
        if slot is None:
            return {"why": why}
        case = "settled"
    elif (str(rec.get("scheduling") or "") == "confirmation" and _record_is(rec, m)
          and a.get("offered") and a.get("state") != "several"):
        slot = sts.match_offered([t for t in rec.get("offered_times") or [] if "T" in str(t)],
                                 a["offered"], tz=tz)
        if slot and hour_open(their_text, slot, now, tz):
            return {"why": "Their answer says no to that time."}
        if slot and off_our_clock(their_text, False, tz, now):
            return {"why": "Their answer names a time on another clock."}
        if slot and another_hour(their_text, slot, a["offered"], now, tz):
            return {"why": "Their answer names a time that was not offered."}
        case = "agreed" if slot else ""
    sent = _dt(sts._when(m)) or now
    may = [c for c in _clauses(offer_words(their_text, False, tz, now)) if not _not_free(c)] if m else []
    limited = [(c, t) for c in may for t in limits(c, sent, tz, a.get("offered") or ())]
    if case == "agreed":
        if any(_not_free(c) for c in _clauses(own)):
            return {"why": "The reply says a time does not work."}
        offer_text = sts._text(msgs[a["offer_index"]]) if "offer_index" in a else ""
        stated = next((n for n in map(acc.stated_minutes, (own, their_text, offer_text)) if n), None)
        slot, why = _agreed(own, slot, their_text, stated, now, tz)
        if slot is None:
            return {"why": why}
    elif case not in ("set", "settled"):
        offered = a["counter"] if a.get("state") == "several" and a.get("inbound_index") == i \
            else their_slots(m, tz, rec, a.get("offered") or ())
        if not offered:
            slot = _set(own, now, tz, a.get("offered") or (), _named_days(msgs, tz, now),
                        [t for c in may for t in limits(c, sent, tz, None if a.get("offered") else ())])
            if slot is None:
                return {"why": "Their latest message offers no time, and the reply sets no one time."}
            case = "set"
    if case not in ("agreed", "set", "settled"):
        what, slot = _took(own, offered, now, tz)
        if what != "took":
            return {"why": {"several": "The reply names several of their times.",
                            "other": "The reply names a time they did not offer."}.get(
                                what, "The reply takes none of their times.")}
        if (slot.get("window") or {}).get("limited"):
            return {"why": "The reply limits the start and does not name it."}
        if not _names_clock(own, slot, tz):
            if a.get("offered") and refuses(their_text, slot, now, tz):
                return {"why": "Their answer says no to that time."}
            at = _dt(slot["start"]).astimezone(tz)
            elsewhere = [_dt(t["start"] or t["end"]).astimezone(tz).date() != at.date() for _, t in limited]
            if any(re.search(r"\bor\b", c, re.I) and not away and not _inside(t, slot, tz)  # "Tue Dec 1 at 2 PM or after 4 PM"
                   for (c, t), away in zip(limited, elsewhere)) or (  # "Tuesday at 2 PM or Wednesday after 1 PM"
                    (any(elsewhere) or _ANY_TIME_ON.search(their_text)) and not any(_says_day(c, at) for c in _clauses(own))):
                return {"why": "The reply names several of their times."}
        case = "took"
    if case in ("took", "set") and any(
            off_our_clock(sts._text(x), sts._own(x, user), tz, now, _dt(slot["start"]).astimezone(tz)) for x in msgs):
        # "2 PM my time", then "see you Tuesday at 2 PM": one clock or the other, nobody can say.
        return {"why": "The thread names that time on another clock."}
    if case in ("took", "set") and not (_on_a_zone(own, tz) or _NEAR_CLOCK[True].search(own)) and any(
            _says_clock(c.group(), _dt(slot["start"]).astimezone(tz)) for x in msgs for c in _off_zone(_each_zone(sts._text(x), tz, now), tz, now)):
        # "2 PM ET", then the same words: he may repeat theirs.
        return {"why": "The thread names that time on another clock."}
    if _THEY_SEND.search(their_text) and not re.search(
            r"\bi(?:'ll| will)\s+send\b[^.?!\n]{0,30}\binvit", own, re.I):
        return {"why": "Their message says they send the invite."}
    start = _dt(slot["start"])
    if start is None:
        return {"why": "The time could not be read."}
    start = _aware(start, tz).astimezone(tz)
    if start < now + GRACE:
        return {"why": "The time has passed."}
    minutes = _length(slot, start, [own, their_text, offer_text],
                      int(ctx.get("default_minutes") or DEFAULT_MINUTES), tz)
    if minutes <= 0 or minutes > MAX_MINUTES:
        return {"why": f"The meeting would be {minutes} minutes long."}
    end = start + timedelta(minutes=minutes)
    people = invitees(draft.get("to"), user)
    if not people:
        return {"why": "No one is left to invite."}
    online, _note = acc.meeting_mode(their_text, own)
    their_name = str(sts._name(m) or "")
    event = {"subject": acc.subject_line(str(draft.get("subject") or m.get("subject") or ""),
                                         first=ctx.get("first") or "", their_name=their_name),
             "start": start.isoformat(), "end": end.isoformat(), "attendees": ",".join(people),
             "online": online, "timezone": ctx.get("tz") or "UTC",
             "conversation_id": str(thread.get("conversation_id") or ""), "source": SOURCE}
    return {"event": event, "when": acc._label(start, end, ctx.get("tz") or "UTC"), "case": case,
            "names": [w for w in their_name.replace(",", " ").split() if len(w) >= 3]}


def worth_reading(text: str, record: dict | None, now: datetime | None = None, tz=None) -> bool:
    """Whether a sent reply may confirm a time, before the thread is read:
    its own words name a dated time, or a day and a clock ("Tuesday at
    2"), or the thread's record says their latest message offers times or
    takes one."""
    own = own_words(text)
    tz = tz or _oc()._zone()
    now = now or datetime.now(timezone.utc)
    if _dated(own, now, tz) or (_ANY_CLOCK.search(own) and _says_day(own, now) is not None):
        return True
    return str((record or {}).get("scheduling") or "") in ("proposes-times", "confirmation")


# ── an invite that exists or waits ────────────────────────────────────

def _event_people(e: dict) -> set[str]:
    return set(addresses([e.get("attendees") or "", e.get("optional_attendees") or ""]))


def _calendars():
    import calendar_people
    return calendar_people


def _made_before(created, since) -> bool:
    made, offered = _dt(created), _dt(since)
    return bool(made and offered and made.tzinfo and offered.tzinfo and made < offered)


def _on_it(e: dict) -> set[str]:
    """The people on a calendar's event besides the owner, less those who
    declined it."""
    return set(e.get("others") or ()) - set(e.get("declined_by") or ())


def _booked_in(window: dict, events: list) -> str:
    """Why the meeting is in the window they took, or ''. A window can hold
    other meetings, so a title says nothing there: the event is no part of
    a series, lies inside the window, is about as long as the offer says,
    has the one who answered on it (who did not decline it) and nobody the
    offer did not go to, and was not made before their answer (`since`,
    where the calendar says when)."""
    them, asked = str(window.get("attendees") or "").lower(), set(window.get("asked") or ())
    for e in events:
        if (not e.get("series") and _in_window(e.get("start"), e.get("end"), window)
                and them in _on_it(e) and set(e.get("others") or ()) <= asked
                and not _made_before(e.get("created"), window.get("since"))):
            return f"it is on your calendar already ({_inert(e.get('title') or 'a meeting')})."
    return ""


def on_calendar(event: dict, names=(), read=None) -> str:
    """Why the meeting is on the calendar already, or '': an event over its
    time (shown busy, tentative or free alike, never an EA hold, an all-day
    entry, a cancelled event or one the owner declined) that one of the
    invitees is on and has not declined, or whose title is the subject or
    names one of them. An event that everyone else on it declined is not
    the meeting, whatever its title. A title counts on the main calendar
    only (calendar_people.is_main): another one may be a family's. A
    calendar that cannot be read says nothing.

    A window they took (`"window": true`, sched_acceptance's probe) needs
    more than that: _booked_in.

    `read(start, end)` gives the events, each as calendar_people.event;
    calendar_people.between when None: one read of every calendar."""
    first, last = _dt(event.get("start")), _dt(event.get("end"))
    if first is None or last is None:
        return ""
    zone, cal = _oc()._zone(), _calendars()
    events = [e for e in (read or cal.between)(_aware(first, zone).astimezone(timezone.utc),
                                               _aware(last, zone).astimezone(timezone.utc))
              if not (e.get("hold") or e.get("all_day") or e.get("cancelled") or e.get("declined")
                      or (e.get("others") and not _on_it(e)))]
    if event.get("window"):
        return _booked_in(event, events)
    people = _event_people(event)
    for e in events:
        title = str(e.get("title") or "")
        if _on_it(e) & people or (_acc().same_meeting(title, event, list(names or ()))
                                  and cal.is_main(e.get("calendar") or "")):
            return f"it is on your calendar already ({_inert(title or 'a meeting')})."
    return ""


def exists(event: dict, *, names=(), staged=(), acceptances=None, offers=None, draft_id: str = "",
           read=None) -> str:
    """Why an invite for the event's time exists or waits already, or '':
    a Create card that waits with one of its people (`staged`, the cards'
    events), the acceptance step's staged record for that thread and time
    (`acceptances`, sched_acceptance LOG, read when None), another live
    offer on a Send card (`offers`, the store's, all but `draft_id`), or the
    meeting on the calendar (on_calendar, `read`). For a window they took
    (`"window": true`), a card's event inside it is that time (_is_time)."""
    conv = str(event.get("conversation_id") or "")
    people = _event_people(event)
    for e in staged or ():
        if isinstance(e, dict) and _is_time(e, event) and _event_people(e) & people:
            return "an invite for that time waits for your Create already."
    if acceptances is None:
        acceptances = _acc()._store_read()
    for r in acceptances or ():
        ev = r.get("event") if isinstance(r, dict) else None
        if r.get("status") == "staged" and isinstance(ev, dict) and conv \
                and r.get("conversation_id") == conv and _same(ev.get("start"), event.get("start")):
            return "the invite for that time was staged when they took it."
    for d, o in (offers or {}).items():
        ev = o.get("event") or {}
        if d != draft_id and o.get("state") in ("offered", "staging", "staged") \
                and ev.get("conversation_id") == conv and _is_time(ev, event):
            return "another card offers this invite already."
    return on_calendar(event, names, read)


def check(event: dict, *, names=(), staged=(), acceptances=None, offers=None, draft_id: str = "",
          runner=None, holds=None, read=None) -> dict:
    """{"exists": why, "refused": why, "taken": [subjects]} for the event's
    time. `staged` are the events of the Create cards that wait, and
    `acceptances` the acceptance step's records (sched_acceptance LOG), read
    when None; `offers` the store's other offers. The calendar is read for
    the meeting itself (exists: on_calendar, `read`), then with the thread's
    own holds left out for what else is there (validate-draft, `runner`); a
    calendar that cannot be read says nothing."""
    start, conv = event.get("start"), str(event.get("conversation_id") or "")
    people = _event_people(event)
    there = exists(event, names=names, staged=staged, acceptances=acceptances, offers=offers,
                   draft_id=draft_id, read=read)
    if there:
        return {"exists": there, "refused": "", "taken": []}
    oc = _oc()
    if holds is None:
        try:
            import offer_holds as holds
        except Exception:
            holds = None
    ignore = []
    if holds is not None and conv:
        try:
            ignore = list(holds.hold_ids(conv))
        except Exception:
            ignore = []
    s, e = _dt(start), _dt(event.get("end"))
    minutes = int((e - s).total_seconds() // 60) if s and e else DEFAULT_MINUTES
    parsed = oc.check([start], sorted(people), duration=minutes, ignore=ignore, runner=runner)
    taken, refused = [], ""
    for i in (parsed or {}).get("issues") or []:
        if not isinstance(i, dict) or i.get("type") != "conflict" or i.get("level") == "hold":
            continue
        subj = str(i.get("conflict_with") or "a meeting")[:160]
        if i.get("theirs") or _acc().same_meeting(subj, event, list(names or ())):
            return {"exists": f"it is on your calendar already ({_inert(subj)}).", "refused": "",
                    "taken": []}
        if i.get("protected") and not refused:
            refused = (f"that time is taken by {_inert(subj)} ({i['protected']}), and someone outside "
                       "the institution does not get it unless you say so.")
        taken.append(subj)
    return {"exists": "", "refused": refused, "taken": taken}


# ── the store ─────────────────────────────────────────────────────────

def _path() -> Path:
    import owner_trust
    d = owner_trust.private_dir()
    if not d.exists():
        os.makedirs(d, mode=0o700, exist_ok=True)
    return d / STORE_NAME


def _parse(text: str) -> dict:
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    if not isinstance(data.get("offers"), dict):
        data["offers"] = {}
    return data


def load() -> dict:
    import owner_trust
    try:
        return _parse(owner_trust.read_owner_file(_path()).decode("utf-8", errors="replace"))["offers"]
    except FileNotFoundError:
        return {}


def _update(fn) -> object:
    """Run fn(offers) under the store's lock and write the result; fn's
    return value is returned."""
    import owner_trust
    out = {}

    def change(old: str):
        data = _parse(old)
        now = time.time()
        data["offers"] = {k: v for k, v in data["offers"].items()
                          if isinstance(v, dict) and now - float(v.get("at") or 0) < KEEP_S}
        out["v"] = fn(data["offers"])
        return json.dumps(data, indent=1)
    owner_trust.update_owner_file(_path(), change)
    return out.get("v")


def remember(draft_id: str, rec: dict) -> None:
    _update(lambda offers: offers.__setitem__(draft_id, dict(rec)))


def claim(draft_id: str) -> dict | None:
    """Move a live offer to staging: the one tap that stages it. None for
    every other caller (a second tap, a retired offer)."""
    def fn(offers):
        rec = offers.get(draft_id)
        if not isinstance(rec, dict) or rec.get("state") != "offered":
            return None
        rec.update(state="staging", state_at=time.time())
        return dict(rec)
    return _update(fn) if draft_id else None


def settle(draft_id: str, state: str, why: str = "", **extra) -> None:
    def fn(offers):
        rec = offers.get(draft_id)
        if isinstance(rec, dict):
            rec.update(state=state, state_at=time.time(), **({"why": why} if why else {}), **extra)
    _update(fn)


# ── the card ──────────────────────────────────────────────────────────

def _cards():
    import card_text  # noqa: F401  (puts botcore on the path)
    from botcore.chat import cards
    return cards


def _inert(text: str, limit: int = 160) -> str:
    """Calendar or mail text in a line of code's words, shown as text."""
    import card_text
    return card_text.inert(text, limit)


def offer_line(when: str) -> str:
    """The card's line under the send's: what the button stages. `when` is
    code's label of the time (sched_render.option_label)."""
    return (f":calendar: Next step: the calendar invite for {when}. "
            "Nothing goes out until you tap Create.")


def card(draft_id: str, rec: dict):
    """The settled Send card with the offer: the send's status line, the
    invite's line, its fields and one button whose value names the draft."""
    c = _cards()
    said = str(rec.get("said") or ":white_check_mark: Sent.").split("\n")
    ev = rec.get("event") or {}
    lines = said[1:] + [offer_line(str(rec.get("when") or ev.get("start") or ""))]
    fields = [c.CardField("To", ", ".join(addresses(ev.get("attendees")))),
              c.CardField("When", str(rec.get("when") or "")),
              c.CardField("Subject", str(ev.get("subject") or ""))]
    route = rec.get("route") or {}
    return c.ConfirmationCard(
        kind=KIND, title=said[0], fields=fields, lines=lines,
        actions=[c.CardAction(ACTION, LABEL, {"draft_id": draft_id}, "primary", "invite")],
        block_id="invite_offer_" + hashlib.sha256(draft_id.encode()).hexdigest()[:16],
        fallback_text="\n".join(said + [lines[-1]]),
        thread_ts=str(route.get("thread_ts") or ""), ea_channel=str(route.get("ea_channel") or ""))


# ── the steps the bot runs ────────────────────────────────────────────

def _record(conversation_id: str) -> dict:
    try:
        import mail_privacy
        return mail_privacy.thread_brief(conversation_id) or {}
    except Exception:
        return {}


def _no_writes() -> str:
    """Why no invite can be made on this install's calendar, or ""."""
    try:
        import accounts
    except ModuleNotFoundError:
        from preprocessor import accounts
    return accounts.calendar_write_refusal(owner=True)


def offer(draft_id: str, conversation_id: str, draft: dict, *, said: str, where: dict, route: dict,
          read, staged=(), ctx: dict | None = None, record: dict | None = None,
          now: datetime | None = None, runner=None, acceptances=None, holds=None, cal=None):
    """After a send: the card that offers the invite, or None. `draft` is
    the reply ({"to", "subject", "text"}), `said` the status line the send
    left on its card, `where` that card ({"channel", "id"}), `route` the
    conversation the draft came from ({"ea_channel", "thread_ts"}), `read`
    get-conversation for a conversation id, `staged` the events of the
    Create cards that wait. The offer is kept in the store."""
    if not draft_id or not conversation_id or _no_writes():
        return None
    rec_ = _record(conversation_id) if record is None else record
    ctx = ctx or _acc().context()
    if not worth_reading(draft.get("text") or "", rec_, now, ZoneInfo(ctx.get("tz") or "UTC")):
        return None
    thread = read(conversation_id) or {}
    if not thread.get("messages"):
        return None
    thread.setdefault("conversation_id", conversation_id)
    got = plan(draft, thread, ctx, record=rec_, now=now)
    if not got.get("event"):
        return None
    seen = check(got["event"], names=got.get("names") or (), staged=staged, acceptances=acceptances,
                 offers=load(), draft_id=draft_id, runner=runner, holds=holds, read=cal)
    if seen["exists"] or seen["refused"]:
        return None
    t = time.time() if now is None else now.timestamp()
    rec = {"event": got["event"], "when": got["when"], "case": got["case"], "names": got.get("names") or [],
           "said": said, "channel": str(where.get("channel") or ""), "message_ts": str(where.get("id") or ""),
           "route": dict(route or {}), "at": t, "checked_at": t, "state": "offered"}
    remember(draft_id, rec)
    return card(draft_id, rec)


def tap(draft_id: str, rec: dict, *, staged=(), now: float | None = None, runner=None,
        acceptances=None, holds=None, cal=None) -> dict:
    """The tap on Send an invite, after claim(): {"event"} to stage for the
    Create card, or {"said"} with why nothing is staged (the store says so
    too). The time and the calendar are read again first."""
    now = time.time() if now is None else now
    ev = rec.get("event") or {}
    start = _dt(ev.get("start"))
    if start is None or start.timestamp() < now + GRACE.total_seconds():
        settle(draft_id, "retired", "passed")
        return {"said": ":zzz: Not staged: the meeting time has passed."}
    cannot = _no_writes()
    if cannot:
        settle(draft_id, "retired", "read-only")
        return {"said": f":no_entry_sign: Not staged: {cannot}"}
    seen = check(ev, names=rec.get("names") or (), staged=staged, acceptances=acceptances,
                 offers=load(), draft_id=draft_id, runner=runner, holds=holds, read=cal)
    if seen["exists"]:
        settle(draft_id, "retired", "exists")
        return {"said": f":calendar: Not staged: {seen['exists']}"}
    if seen["refused"]:
        settle(draft_id, "retired", "refused")
        return {"said": f":no_entry_sign: Not staged: {seen['refused']}"}
    return {"event": ev}


def again(draft_id: str) -> None:
    """A tap whose Create card could not be posted: the offer is live again."""
    settle(draft_id, "offered")


def staged_line(rec: dict, link: str = "") -> str:
    """The status line after a tap staged the invite, with a link to its
    Create card when the chat gives one."""
    there = f" Its Create card: <{link}|open it>." if link else ""
    return (f":calendar: The invite for {rec.get('when') or 'that time'} is ready. "
            f"Tap Create on its card to send it.{there}")


def result(rec: dict, line: str) -> str:
    """The card's status line after the offer: the send's line, then `line`."""
    return f"{rec.get('said') or ':white_check_mark: Sent.'}\n{line}"


def sweep(*, staged=(), now: float | None = None, runner=None, acceptances=None, holds=None,
          cal=None) -> list:
    """[(draft id, record, status line)] for each live offer whose button
    goes now: its time passed, its click window ended, or the meeting is on
    the calendar or staged (read again at most every RECHECK_S). Each one
    leaves the store's live set."""
    now = time.time() if now is None else now
    out = []
    offers = load()
    for d, rec in offers.items():
        if rec.get("state") != "offered":
            continue
        ev = rec.get("event") or {}
        start = _dt(ev.get("start"))
        line, why = "", ""
        if start is None or start.timestamp() < now:
            line, why = ":zzz: No invite was sent: the meeting time has passed.", "passed"
        elif now - float(rec.get("at") or 0) > CLICK_WINDOW_S:
            line, why = ":zzz: No invite was sent.", "expired"
        elif now - float(rec.get("checked_at") or 0) >= RECHECK_S:
            seen = check(ev, names=rec.get("names") or (), staged=staged, acceptances=acceptances,
                         offers=offers, draft_id=d, runner=runner, holds=holds, read=cal)
            if seen["exists"]:
                line, why = f":calendar: No invite needed: {seen['exists']}", "exists"
            else:
                settle(d, "offered", checked_at=now)
        if line:
            settle(d, "retired", why)
            out.append((d, rec, result(rec, line)))
    return out


# ── the bot's three runs ──────────────────────────────────────────────

NOT_POSTED_LINE = ":warning: The Create card was not posted. Ask me to stage the invite."
FAILED_LINE = "The invite was not staged. Try again in a minute."


@dataclass
class Hooks:
    """What the bot lends the offer.

    read(conversation id) -> dict       get-conversation, as the owner
    staged() -> [event]                 the events of the Create cards that wait
    draw(channel, card id, card) -> bool  the card drawn again in place, its
                                        button known to the card registry
    status(channel, card id, line)      the card's buttons give way to a line
    create(channel, thread, event) -> (channel, card id) | None
                                        the Create card posted for the event,
                                        in the conversation the draft came from
    link(channel, card id) -> str       a link to a card, '' where the chat has none
    warn(text)                          a log line
    """
    read: Callable[[str], dict]
    staged: Callable[[], list]
    draw: Callable[[str, str, object], bool]
    status: Callable[[str, str, str], None]
    create: Callable[[str, str, dict], object]
    link: Callable[[str, str], str] = lambda channel, card_id: ""
    warn: Callable[[str], None] = lambda text: None


def after_send(draft_id: str, conversation_id: str, draft: dict, *, said: str, where: dict,
               route: dict, hooks: Hooks, **kw) -> bool:
    """After a send left `said` on its card: the offer drawn on that card
    when the reply confirms a time (offer). True when it was drawn."""
    try:
        got = offer(draft_id, conversation_id, draft, said=said, where=where, route=route,
                    read=hooks.read, staged=hooks.staged(), **kw)
        return bool(got is not None and hooks.draw(str(where.get("channel") or ""), str(where.get("id") or ""), got))
    except Exception as e:
        hooks.warn(f"invite offer for ...{draft_id[-12:]} not made: {e}")
        return False


def on_tap(draft_id: str, channel: str, card_id: str, hooks: Hooks, **kw) -> str:
    """The whole tap on Send an invite, once the bot checked who pressed it
    and the click window: claim it, read the time and the calendar again,
    post the Create card and say so on the card, linked to it. A second tap
    finds it answered; a Create card that could not be posted gives the
    offer back with a line on it. Returns what happened."""
    rec = claim(draft_id)
    hooks.status(channel, card_id, BUSY_LINE if rec else GONE_LINE)
    if rec is None:
        return "gone"
    route = rec.get("route") or {}
    try:
        got = tap(draft_id, rec, staged=hooks.staged(), **kw)
        if not got.get("event"):
            hooks.status(channel, card_id, result(rec, got["said"]))
            return "refused"
        where = hooks.create(str(route.get("ea_channel") or ""), str(route.get("thread_ts") or ""), got["event"])
        if not where or not where[1]:
            settle(draft_id, "retired", "not-posted")
            hooks.status(channel, card_id, result(rec, NOT_POSTED_LINE))
            return "not-posted"
        settle(draft_id, "staged")
        try:
            link = hooks.link(where[0], where[1]) or ""
        except Exception:
            link = ""
        hooks.status(channel, card_id, result(rec, staged_line(rec, link)))
        return "staged"
    except Exception as e:
        hooks.warn(f"invite for ...{draft_id[-12:]} not staged: {e}")
        again(draft_id)
        drawn = card(draft_id, rec)
        drawn.failed = FAILED_LINE
        hooks.draw(channel, card_id, drawn)
        return "failed"


def sweep_cards(hooks: Hooks, **kw) -> int:
    """The router's sweep: each offer whose button goes now gets its line
    (sweep). Returns how many."""
    gone = sweep(staged=hooks.staged(), **kw)
    for _d, rec, line in gone:
        hooks.status(str(rec.get("channel") or ""), str(rec.get("message_ts") or ""), line)
    return len(gone)


def report() -> dict:
    """The offers by state and the retired ones by why: counts only."""
    by: dict = {}
    for rec in load().values():
        key = rec.get("state") or "?"
        if key == "retired":
            key = f"retired:{rec.get('why') or '?'}"
        by[key] = by.get(key, 0) + 1
    return by


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="verb", required=True)
    sub.add_parser("report", help="the offers by state, counts only")
    ap.parse_args(argv)
    print(json.dumps(report(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
