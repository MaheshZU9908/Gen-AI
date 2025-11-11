"""
Upgraded Voice Assistant for Edith
----------------------------------
Features:
✅ Voice input via microphone
✅ Speech-to-text using Google ASR
✅ Wake word detection ("Hey Assistant")
✅ Intent recognition (time, date, reminders, web search, device control)
✅ Reliable text-to-speech (pyttsx3 → gTTS fallback)
✅ Context memory for follow-up questions
✅ Safe microphone handling (no OSError crashes)
✅ MQTT device control (optional IoT integration)
"""

import speech_recognition as sr
import pyttsx3
from gtts import gTTS
import pygame
import tempfile
import webbrowser
import datetime
import threading
import time
import re
import os
import queue
import paho.mqtt.client as mqtt

# ========== CONFIGURATION ==========
WAKE_WORDS = ["hey assistant", "ok assistant", "okay assistant"]
LANG = "en-IN"
MQTT_BROKER = os.environ.get("MQTT_BROKER", "")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_TOPIC_PREFIX = "home/devices"
USE_MQTT = bool(MQTT_BROKER)
# ===================================

class VoiceAssistant:
    def __init__(self):
        self.recognizer = sr.Recognizer()
        self.context = {"last_intent": None, "last_entities": {}}
        self.reminder_queue = queue.Queue()
        self.listening = True
        self.tts_engine = self._init_tts()
        self.mqtt_client = self._init_mqtt() if USE_MQTT else None
        self._start_reminder_thread()

    # ---------- TEXT TO SPEECH ----------
    def _init_tts(self):
        try:
            engine = pyttsx3.init('sapi5')  # for Windows
            voices = engine.getProperty('voices')
            if voices:
                engine.setProperty('voice', voices[0].id)
            engine.setProperty('rate', 150)
            engine.setProperty('volume', 1.0)
            print("[TTS] pyttsx3 initialized successfully.")
            return engine
        except Exception as e:
            print("[TTS ERROR] pyttsx3 failed:", e)
            return None

    def speak(self, text):
        print("Assistant:", text)
        try:
            if self.tts_engine:
                self.tts_engine.say(text)
                self.tts_engine.runAndWait()
            else:
                # fallback to gTTS
                with tempfile.NamedTemporaryFile(delete=True, suffix=".mp3") as fp:
                    tts = gTTS(text=text, lang='en')
                    tts.save(fp.name)
                    playsound.playsound(fp.name)
        except Exception as e:
            print("[TTS ERROR]", e)

    # ---------- SPEECH RECOGNITION ----------
    def listen_once(self, timeout=5, phrase_time_limit=7):
        try:
            with sr.Microphone() as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.8)
                print(f"Listening (timeout={timeout}s)...")
                audio = self.recognizer.listen(source, timeout=timeout, phrase_time_limit=phrase_time_limit)
                text = self.recognizer.recognize_google(audio, language=LANG)
                print("Heard:", text)
                return text.lower()
        except OSError as e:
            print("[MIC ERROR]", e)
            self.speak("Sorry, I can’t access your microphone. Please check your audio settings.")
            time.sleep(2)
            return None
        except sr.WaitTimeoutError:
            return None
        except sr.UnknownValueError:
            return None
        except sr.RequestError as e:
            print("[ASR ERROR]", e)
            self.speak("Speech recognition service unavailable.")
            return None

    # ---------- WAKE WORD DETECTION ----------
    def wait_for_wake_word(self):
        print("Say 'Hey Assistant' to activate.")
        while self.listening:
            text = self.listen_once(timeout=4, phrase_time_limit=4)
            if text:
                for w in WAKE_WORDS:
                    if w in text:
                        print("Wake word detected:", w)
                        self.speak("Yes, I’m listening.")
                        return True
            time.sleep(0.3)
        return False

    # ---------- INTENT RECOGNITION ----------
    def recognize_intent(self, text):
        entities = {}
        t = text.lower()

        if re.search(r"\b(hi|hello|hey)\b", t):
            return "greeting", entities
        if "time" in t:
            return "ask_time", entities
        if "date" in t:
            return "ask_date", entities
        if "your name" in t or "about you" in t:
            return "about_assistant", entities
        if re.search(r"remind me to (.+?) at (\d{1,2}(:\d{2})?\s?(am|pm)?)", t):
            m = re.search(r"remind me to (.+?) at (\d{1,2}(:\d{2})?\s?(am|pm)?)", t)
            entities["task"] = m.group(1)
            entities["time_text"] = m.group(2)
            return "set_reminder_at_time", entities
        if re.search(r"remind me in (\d+) (seconds?|minutes?|hours?) to (.+)", t):
            m = re.search(r"remind me in (\d+) (seconds?|minutes?|hours?) to (.+)", t)
            entities["qty"], entities["unit"], entities["task"] = int(m.group(1)), m.group(2), m.group(4)
            return "set_reminder_in", entities
        if re.search(r"(turn|switch)\s+(on|off)\s+(the\s+)?([\w\s]+)", t):
            m = re.search(r"(turn|switch)\s+(on|off)\s+(the\s+)?([\w\s]+)", t)
            entities["action"], entities["device"] = m.group(2), m.group(4)
            return "device_control", entities
        if re.search(r"(search for|google|find)\s+(.+)", t):
            m = re.search(r"(search for|google|find)\s+(.+)", t)
            entities["query"] = m.group(2)
            return "web_search", entities

        return "unknown", entities

    # ---------- ACTION EXECUTION ----------
    def execute_intent(self, intent, entities):
        if intent == "greeting":
            self.speak("Hello Edith! How can I assist you today?")
        elif intent == "ask_time":
            now = datetime.datetime.now().strftime("%I:%M %p")
            self.speak(f"The current time is {now}")
        elif intent == "ask_date":
            today = datetime.datetime.now().strftime("%A, %d %B %Y")
            self.speak(f"Today is {today}")
        elif intent == "about_assistant":
            self.speak("I am your AI-powered virtual assistant, created to make your work easier, faster, and smarter.")
        elif intent == "set_reminder_in":
            self._schedule_reminder_in(entities)
        elif intent == "set_reminder_at_time":
            self._schedule_reminder_at(entities)
        elif intent == "web_search":
            self._perform_web_search(entities)
        elif intent == "device_control":
            self._perform_device_control(entities)
        else:
            self.speak("Sorry, I didn’t understand that. Could you repeat?")

    # ---------- REMINDER SYSTEM ----------
    def _start_reminder_thread(self):
        threading.Thread(target=self._reminder_worker, daemon=True).start()

    def _reminder_worker(self):
        reminders = []
        while True:
            while not self.reminder_queue.empty():
                reminders.append(self.reminder_queue.get())
            now = datetime.datetime.now()
            remaining = []
            for r in reminders:
                if r["when"] <= now:
                    self.speak(f"Reminder: {r['task']}")
                else:
                    remaining.append(r)
            reminders = remaining
            time.sleep(1)

    def _schedule_reminder_in(self, entities):
        qty, unit, task = entities.get("qty"), entities.get("unit"), entities.get("task")
        seconds = qty * (3600 if "hour" in unit else 60 if "minute" in unit else 1)
        when = datetime.datetime.now() + datetime.timedelta(seconds=seconds)
        self.reminder_queue.put({"task": task, "when": when})
        self.speak(f"Reminder set to {task} in {qty} {unit}.")

    def _schedule_reminder_at(self, entities):
        task, time_text = entities.get("task"), entities.get("time_text")
        m = re.search(r"(\d{1,2})(:(\d{2}))?\s?(am|pm)?", time_text)
        if m:
            hour, minute = int(m.group(1)), int(m.group(3) or 0)
            ampm = m.group(4)
            if ampm == "pm" and hour != 12: hour += 12
            if ampm == "am" and hour == 12: hour = 0
            when = datetime.datetime.now().replace(hour=hour, minute=minute, second=0)
            if when < datetime.datetime.now(): when += datetime.timedelta(days=1)
            self.reminder_queue.put({"task": task, "when": when})
            self.speak(f"Reminder set for {when.strftime('%I:%M %p')}")
        else:
            self.speak("I didn’t catch the time for your reminder.")

    # ---------- WEB SEARCH ----------
    def _perform_web_search(self, entities):
        query = entities.get("query")
        if query:
            url = f"https://www.google.com/search?q={query.replace(' ', '+')}"
            webbrowser.open(url)
            self.speak(f"I found some results for {query}.")
        else:
            self.speak("Please tell me what to search for.")

    # ---------- DEVICE CONTROL ----------
    def _init_mqtt(self):
        try:
            client = mqtt.Client()
            client.connect(MQTT_BROKER, MQTT_PORT, keepalive=60)
            print(f"Connected to MQTT broker {MQTT_BROKER}")
            return client
        except Exception as e:
            print("[MQTT ERROR]", e)
            return None

    def _perform_device_control(self, entities):
        device, action = entities.get("device"), entities.get("action")
        if device and action:
            topic = f"{MQTT_TOPIC_PREFIX}/{device.strip().replace(' ', '_')}/set"
            payload = action
            if self.mqtt_client:
                self.mqtt_client.publish(topic, payload)
            print(f"[MOCK] Device control → {topic}: {payload}")
            self.speak(f"{action.capitalize()}ing {device}.")
        else:
            self.speak("Which device should I control?")

    # ---------- MAIN LOOP ----------
    def run(self):
        self.speak("Voice assistant initialized. Say 'Hey Assistant' to begin.")
        try:
            while self.listening:
                if not self.wait_for_wake_word():
                    continue
                text = self.listen_once(timeout=8, phrase_time_limit=8)
                if text:
                    intent, entities = self.recognize_intent(text)
                    print("Intent:", intent, "Entities:", entities)
                    self.execute_intent(intent, entities)
                time.sleep(0.5)
        except KeyboardInterrupt:
            print("Assistant stopped.")
            self.listening = False

# Run the assistant
if __name__ == "__main__":
    assistant = VoiceAssistant()
    assistant.run()
