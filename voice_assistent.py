"""
voice_assistant.py
A modular voice assistant prototype with:
1. Microphone input capture
2. Speech-to-text (Google Speech via SpeechRecognition)
3. Simple intent recognition (rule-based, with context)
4. Action execution: web search, reminders, device control (MQTT)
5. Text-to-speech (pyttsx3)
6. Wake-word detection ("hey assistant")
7. Context management (holds last intent and simple follow-ups)
8. Device control integration example via MQTT (optional)

Note: This is a prototype. Replace or extend NLU with a proper model (Rasa/HF etc.)
and ASR with Whisper/VOSK for production/offline usage.
"""

import speech_recognition as sr
import pyttsx3
import threading
import time
import datetime
import webbrowser
import schedule
import paho.mqtt.client as mqtt
import queue
import re
import os

# ---------- Configuration ----------
WAKE_WORDS = ["hey assistant", "okay assistant", "assistant"]
LANG = "en-IN"  # change as you need
MQTT_BROKER = os.environ.get("MQTT_BROKER", "")  # set to "broker.hivemq.com" or your broker
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_TOPIC_PREFIX = "home/devices"   # example prefix: home/devices/{device}/set
USE_MQTT = bool(MQTT_BROKER)         # True if environment var provided
# -----------------------------------

class VoiceAssistant:
    def __init__(self):
        # ASR
        self.recognizer = sr.Recognizer()
        # TTS
        self.tts_engine = pyttsx3.init()
        self.tts_engine.setProperty('rate', 150)
        # Context (very simple)
        self.context = {
            "last_intent": None,
            "last_entities": {}
        }
        # Reminder queue & scheduler
        self.reminder_queue = queue.Queue()
        self._start_schedule_thread()

        # MQTT client for device control (optional)
        self.mqtt_client = None
        if USE_MQTT:
            self._setup_mqtt()

        self.listening = True  # global flag to stop threads

    # ---------------- TTS ----------------
    def speak(self, text):
        print("Assistant:", text)
        try:
            self.tts_engine.say(text)
            self.tts_engine.runAndWait()
        except Exception as e:
            print("TTS error:", e)

    # ---------------- ASR Helpers ----------------
    def listen_once(self, timeout=5, phrase_time_limit=7):
        """
        Listen to microphone once and return recognized text or None.
        Short timeout and phrase_time_limit for wake-word detection use.
        """
        with sr.Microphone() as source:
            self.recognizer.adjust_for_ambient_noise(source, duration=0.6)
            print("Listening (timeout={}s)...".format(timeout))
            try:
                audio = self.recognizer.listen(source, timeout=timeout, phrase_time_limit=phrase_time_limit)
                text = self.recognizer.recognize_google(audio, language=LANG)
                print("Heard:", text)
                return text.lower()
            except sr.WaitTimeoutError:
                # nothing spoken before timeout
                return None
            except sr.UnknownValueError:
                return None
            except sr.RequestError as e:
                print("ASR request error:", e)
                return None

    # ---------------- Wake-word detection ----------------
    def wait_for_wake_word(self):
        """
        Continuously listen for the wake word using short ASR calls.
        When detected, returns True so caller can start full listening for command.
        """
        print("Wake-word listener started. Say 'Hey Assistant' to activate.")
        while self.listening:
            text = self.listen_once(timeout=4, phrase_time_limit=4)
            if text:
                for w in WAKE_WORDS:
                    if w in text:
                        print("Wake word detected:", w)
                        self.speak("Yes?")
                        return True
            # small sleep to avoid busy-looping
            time.sleep(0.2)
        return False

    # ---------------- Intent recognition (simple rule-based) ----------------
    def recognize_intent(self, text):
        """
        Very simple intent recognizer. Replace with ML model as needed.
        Returns (intent_name, entities_dict)
        """
        entities = {}
        t = text.lower()

        # greetings
        if re.search(r"\b(hi|hello|hey)\b", t):
            return "greeting", entities

        # time query
        if "time" in t:
            return "ask_time", entities

        # date query
        if "date" in t:
            return "ask_date", entities

        # set reminder - simple patterns like "remind me to X at HH:MM" or "remind me in 10 minutes to X"
        m = re.search(r"remind me to (.+?) at (\d{1,2}(:\d{2})? ?(am|pm)?)", t)
        if m:
            entities["task"] = m.group(1).strip()
            entities["time_text"] = m.group(2).strip()
            return "set_reminder_at_time", entities

        m2 = re.search(r"remind me in (\d+) (second|seconds|minute|minutes|hour|hours) to (.+)", t)
        if m2:
            qty = int(m2.group(1))
            unit = m2.group(2)
            entities["qty"] = qty
            entities["unit"] = unit
            entities["task"] = m2.group(3).strip()
            return "set_reminder_in", entities

        # device control: "turn on the living room light", "switch off fan"
        m3 = re.search(r"\b(turn|switch)\s+(on|off)\s+(the\s+)?(?P<device>[\w\s]+)", t)
        if m3:
            entities["action"] = m3.group(2)
            entities["device"] = m3.group("device").strip()
            return "device_control", entities

        # web search: "search for X", "google X", "find X"
        m4 = re.search(r"\b(search for|google|find)\s+(.+)", t)
        if m4:
            entities["query"] = m4.group(2).strip()
            return "web_search", entities

        # fallback: if last intent expecting a follow-up e.g., "what about tomorrow?"
        if self.context["last_intent"] == "set_reminder_ask_time":
            # try parse a time from t
            entities["time_text"] = t
            return "set_reminder_at_time", entities

        # unknown
        return "unknown", entities

    # ---------------- Action execution ----------------
    def execute_intent(self, intent, entities):
        """
        Map recognized intent to an action.
        """
        if intent == "greeting":
            self.context["last_intent"] = "greeting"
            self.speak("Hello! How can I help you today?")

        elif intent == "ask_time":
            now = datetime.datetime.now().strftime("%I:%M %p")
            self.context["last_intent"] = "ask_time"
            self.speak(f"The current time is {now}")

        elif intent == "ask_date":
            today = datetime.datetime.now().strftime("%A, %d %B %Y")
            self.context["last_intent"] = "ask_date"
            self.speak(f"Today is {today}")

        elif intent == "set_reminder_in":
            qty = entities.get("qty")
            unit = entities.get("unit")
            task = entities.get("task")
            seconds = self._convert_to_seconds(qty, unit)
            when = datetime.datetime.now() + datetime.timedelta(seconds=seconds)
            self._schedule_reminder(task, when)
            self.context["last_intent"] = "set_reminder"
            self.speak(f"Okay, I will remind you to {task} in {qty} {unit}.")

        elif intent == "set_reminder_at_time":
            task = entities.get("task", "your task")
            time_text = entities.get("time_text")
            # Try parse time_text into a datetime (very simple parsing)
            scheduled_dt = self._parse_time_text(time_text)
            if scheduled_dt:
                self._schedule_reminder(task, scheduled_dt)
                self.context["last_intent"] = "set_reminder"
                self.speak(f"Reminder set for {scheduled_dt.strftime('%I:%M %p on %d %b %Y')}")
            else:
                # ask follow up for time
                self.context["last_intent"] = "set_reminder_ask_time"
                self.context["last_entities"] = {"task": task}
                self.speak("I didn't catch the time. When should I remind you?")

        elif intent == "web_search":
            q = entities.get("query")
            if q:
                url = "https://www.google.com/search?q=" + webbrowser.quote(q)
                webbrowser.open(url)
                self.speak(f"I opened search results for {q}")
            else:
                self.speak("What would you like me to search for?")

        elif intent == "device_control":
            device = entities.get("device")
            action = entities.get("action")
            if device and action:
                ok = self._control_device(device, action)
                if ok:
                    self.speak(f"{action.capitalize()}ing {device}.")
                else:
                    self.speak(f"Failed to control {device}.")
            else:
                self.speak("Which device and what action?")

        elif intent == "unknown":
            self.context["last_intent"] = "unknown"
            self.speak("Sorry, I didn't understand that. Could you please rephrase?")

        else:
            self.speak("I can not handle that intent yet.")

    # ---------------- Utility functions ----------------
    def _convert_to_seconds(self, qty, unit):
        unit = unit.lower()
        if "second" in unit:
            return qty
        if "minute" in unit:
            return qty * 60
        if "hour" in unit:
            return qty * 3600
        return qty

    def _parse_time_text(self, time_text):
        """
        Very naive time parser: accepts times like "7 pm", "19:30", "7:30 am" or "tomorrow 9 am".
        Returns a datetime or None.
        For production, use dateparser or parsedatetime library.
        """
        if not time_text:
            return None
        time_text = time_text.lower().strip()
        # handle "tomorrow" + time
        tomorrow = False
        if "tomorrow" in time_text:
            tomorrow = True
            time_text = time_text.replace("tomorrow", "").strip()
        # get hour:minute and am/pm
        m = re.search(r"(\d{1,2})(:(\d{2}))?\s*(am|pm)?", time_text)
        if m:
            hour = int(m.group(1))
            minute = int(m.group(3) or 0)
            ampm = m.group(4)
            if ampm:
                if ampm == "pm" and hour != 12:
                    hour += 12
                if ampm == "am" and hour == 12:
                    hour = 0
            now = datetime.datetime.now()
            target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if tomorrow or target <= now:
                target += datetime.timedelta(days=1)
            return target
        return None

    # ---------------- Reminders ----------------
    def _schedule_reminder(self, task, when_dt):
        """
        Use schedule library + a queue to run reminders in background thread.
        We'll enqueue a reminder and schedule a check.
        """
        item = {"task": task, "when": when_dt}
        self.reminder_queue.put(item)
        print("Scheduled reminder:", item)

    def _start_schedule_thread(self):
        thread = threading.Thread(target=self._reminder_worker, daemon=True)
        thread.start()

    def _reminder_worker(self):
        """
        Worker checks reminders and speaks them when the time arrives.
        """
        reminders = []
        while True:
            # fetch new reminders
            try:
                while not self.reminder_queue.empty():
                    r = self.reminder_queue.get_nowait()
                    reminders.append(r)
            except Exception:
                pass

            now = datetime.datetime.now()
            remaining = []
            for r in reminders:
                if r["when"] <= now:
                    self.speak(f"Reminder: {r['task']}")
                else:
                    remaining.append(r)
            reminders = remaining
            time.sleep(1)

    # ---------------- MQTT device control ----------------
    def _setup_mqtt(self):
        try:
            client = mqtt.Client()
            client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
            self.mqtt_client = client
            print(f"Connected to MQTT broker {MQTT_BROKER}:{MQTT_PORT}")
        except Exception as e:
            print("MQTT connection failed:", e)
            self.mqtt_client = None

    def _control_device(self, device_name, action):
        """
        Publish a message to MQTT topic for device control.
        Device name is normalized to a topic-friendly string.
        """
        topic_device = re.sub(r"\s+", "_", device_name.strip().lower())
        topic = f"{MQTT_TOPIC_PREFIX}/{topic_device}/set"
        payload = action.lower()
        if self.mqtt_client:
            try:
                self.mqtt_client.publish(topic, payload)
                print("Published to", topic, payload)
                return True
            except Exception as e:
                print("MQTT publish error:", e)
                return False
        else:
            # Mock behavior: print and return success
            print(f"[MOCK] Would publish to {topic} payload={payload}")
            return True

    # ---------------- Main loop ----------------
    def run(self):
        """
        Main loop: wait for wake word, then listen longer for a command and respond.
        """
        self.speak("Voice assistant starting. Say 'Hey Assistant' to begin.")
        try:
            while self.listening:
                woke = self.wait_for_wake_word()
                if not woke:
                    break
                # After wake word detected, listen longer for user's command
                cmd_text = self.listen_once(timeout=8, phrase_time_limit=8)
                if not cmd_text:
                    self.speak("I didn't hear anything. Say the command again.")
                    continue
                intent, entities = self.recognize_intent(cmd_text)
                print("Intent:", intent, "Entities:", entities)
                self.execute_intent(intent, entities)
                # small pause to avoid repeated immediate wake
                time.sleep(0.5)
        except KeyboardInterrupt:
            print("Stopping assistant.")
            self.listening = False

# ---------------- Run assistant ----------------
if __name__ == "__main__":
    assistant = VoiceAssistant()
    assistant.run()
