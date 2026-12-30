document.addEventListener("DOMContentLoaded", function () {
    const form = document.getElementById("reminder-form");
    const micButton = document.getElementById("mic-button");
    const micButtonLabel = document.getElementById("mic-button-label");
    const geminiAudioBtn = document.getElementById("gemini-audio-button");
    const geminiAudioLabel = document.getElementById("gemini-audio-label");
    const liveMicButton = document.getElementById("live-mic-button");
    const liveMicLabel = document.getElementById("live-mic-label");
    const submitButton = document.getElementById("submit-button");
    const commandInput = document.getElementById("command");
    const inputMethod = document.getElementById("input_method");
    const voiceStatus = document.getElementById("voice-status");
    const autoProceedToggle = document.getElementById("auto-proceed-toggle");
    const voiceReplyToggle = document.getElementById("voice-reply-toggle");
    const voiceLangSelect = document.getElementById("voice-lang-select");
    const modeIndicator = document.getElementById("mode-indicator");
    const statusBadge = document.getElementById("assistant-status-badge");
    const statusText = document.getElementById("assistant-status-text");
    const responseSlot = document.getElementById("response-slot");
    const remindersList = document.getElementById("reminders-list");
    const remindersCount = document.getElementById("reminders-count");
    const remindersFeedback = document.getElementById("reminders-feedback");
    const phoneEditToggle = document.getElementById("phone-edit-toggle");
    const phoneForm = document.getElementById("phone-form");
    const phoneInput = document.getElementById("phone-number-input");
    const phoneDisplay = document.getElementById("user-phone-display");
    const phoneSaveBtn = document.getElementById("phone-save-btn");
    const phoneCancelBtn = document.getElementById("phone-cancel-btn");

    if (!form || !commandInput || !responseSlot) {
        return;
    }

    const AUTO_PROCEED_STORAGE_KEY = "remindai_auto_proceed";
    const VOICE_REPLY_STORAGE_KEY = "remindai_voice_reply";
    const VOICE_LANG_STORAGE_KEY = "remindai_voice_lang";

    // micMode: "idle" | "single" | "live"
    let micMode = "idle";
    let pendingMode = null;
    let isRecognizing = false;
    let isSubmitting = false;
    let pendingAutoSubmit = false;
    let committedText = commandInput.value.trim();
    let unsubmittedInterim = "";
    let nextResultIndex = 0;
    let restartTimer = null;
    let interimFlushTimer = null;
    let consecutiveErrors = 0;

    let isSpeaking = false;
    let pausedForTts = false;
    let ttsSafetyTimer = null;
    let cachedVoices = [];
    let recognitionRef = null;
    let startRecognitionRef = null;
    let stopVoiceRef = null;

    function loadVoices() {
        if (!window.speechSynthesis || typeof window.speechSynthesis.getVoices !== "function") {
            return;
        }
        const voices = window.speechSynthesis.getVoices();
        if (Array.isArray(voices) && voices.length > 0) {
            cachedVoices = voices;
        }
    }

    if (window.speechSynthesis) {
        loadVoices();
        if (typeof window.speechSynthesis.onvoiceschanged !== "undefined") {
            window.speechSynthesis.onvoiceschanged = loadVoices;
        }
    }

    function getSelectedVoiceLang() {
        return voiceLangSelect && voiceLangSelect.value === "hi-IN" ? "hi-IN" : "en-IN";
    }

    if (voiceLangSelect) {
        const savedLang = localStorage.getItem(VOICE_LANG_STORAGE_KEY);
        if (savedLang === "hi-IN" || savedLang === "en-IN") {
            voiceLangSelect.value = savedLang;
        }
    }

    if (autoProceedToggle) {
        const storedAutoProceed = localStorage.getItem(AUTO_PROCEED_STORAGE_KEY);
        autoProceedToggle.checked = storedAutoProceed !== "false";
        autoProceedToggle.addEventListener("change", function () {
            localStorage.setItem(AUTO_PROCEED_STORAGE_KEY, String(autoProceedToggle.checked));
            if (micMode === "live" && voiceStatus) {
                voiceStatus.textContent = autoProceedToggle.checked
                    ? "Live Mic ON (Auto-Proceed ON) — Speak and I will process automatically."
                    : "Live Mic ON — Speak to type continuously.";
            } else if (micMode === "single" && voiceStatus) {
                voiceStatus.textContent = autoProceedToggle.checked
                    ? "Speak (Auto-Proceed ON) — Say your command once."
                    : "Listening... Speak your command.";
            }
        });
    }

    function isAutoProceedEnabled() {
        return Boolean(autoProceedToggle && autoProceedToggle.checked);
    }

    if (voiceReplyToggle) {
        const storedVoiceReply = localStorage.getItem(VOICE_REPLY_STORAGE_KEY);
        voiceReplyToggle.checked = storedVoiceReply !== "false";
        voiceReplyToggle.addEventListener("change", function () {
            localStorage.setItem(VOICE_REPLY_STORAGE_KEY, String(voiceReplyToggle.checked));
            if (!voiceReplyToggle.checked) {
                stopSpeaking();
            }
        });
    }

    function isVoiceReplyEnabled() {
        return Boolean(
            (!voiceReplyToggle || voiceReplyToggle.checked) &&
            window.speechSynthesis &&
            typeof window.SpeechSynthesisUtterance === "function"
        );
    }

    function pickBestVoice(langPrefix) {
        loadVoices();
        const lower = (langPrefix || "").toLowerCase();
        const exact = cachedVoices.find(function (v) {
            return (v.lang || "").toLowerCase() === lower;
        });
        if (exact) {
            return exact;
        }
        const shortCode = lower.split("-")[0];
        return cachedVoices.find(function (v) {
            return (v.lang || "").toLowerCase().startsWith(shortCode);
        }) || null;
    }

    function stopSpeaking() {
        if (ttsSafetyTimer) {
            clearTimeout(ttsSafetyTimer);
            ttsSafetyTimer = null;
        }
        isSpeaking = false;
        pausedForTts = false;
        if (window.speechSynthesis && typeof window.speechSynthesis.cancel === "function") {
            try {
                window.speechSynthesis.cancel();
            } catch (err) {
                // Ignore speechSynthesis cancel errors
            }
        }
        updateMicUI();
    }

    function speakAssistantReply(data, onAfterSpeak) {
        const rawText = (data && (data.tts_text || data.response)) ? String(data.tts_text || data.response).trim() : "";
        if (!rawText || !isVoiceReplyEnabled()) {
            if (typeof onAfterSpeak === "function") {
                onAfterSpeak();
            }
            return;
        }

        stopSpeaking();

        let textToSpeak = rawText;
        let targetLang = "en-IN";
        let chosenVoice = pickBestVoice("en-IN") || pickBestVoice("en");

        if (data && data.language === "hi") {
            const hiVoice = pickBestVoice("hi-IN") || pickBestVoice("hi");
            const hiText = String(data.tts_text_hi || "").trim();
            if (hiVoice && hiText && /[\u0900-\u097F]/.test(hiText)) {
                textToSpeak = hiText;
                targetLang = "hi-IN";
                chosenVoice = hiVoice;
            }
        }

        if (restartTimer) {
            clearTimeout(restartTimer);
            restartTimer = null;
        }
        if (isRecognizing && recognitionRef) {
            pausedForTts = true;
            try {
                recognitionRef.stop();
            } catch (err) {
                // Ignore stop error
            }
        }

        isSpeaking = true;
        updateMicUI();

        let done = false;
        function finishSpeech() {
            if (done) {
                return;
            }
            done = true;
            if (ttsSafetyTimer) {
                clearTimeout(ttsSafetyTimer);
                ttsSafetyTimer = null;
            }
            isSpeaking = false;
            const wasPausedForTts = pausedForTts;
            pausedForTts = false;
            updateMicUI();

            if (typeof onAfterSpeak === "function") {
                onAfterSpeak();
                return;
            }
            if ((micMode === "live" || wasPausedForTts) && micMode === "live" && startRecognitionRef) {
                if (voiceStatus && isAutoProceedEnabled()) {
                    voiceStatus.textContent = "Live Mic ON — Speak your next command anytime.";
                }
                setTimeout(function () {
                    if (micMode === "live" && !isSpeaking && startRecognitionRef) {
                        startRecognitionRef();
                    }
                }, 180);
            }
        }

        try {
            const utterance = new window.SpeechSynthesisUtterance(textToSpeak);
            utterance.lang = targetLang;
            if (chosenVoice) {
                utterance.voice = chosenVoice;
            }
            utterance.rate = 1.0;
            utterance.pitch = 1.0;
            utterance.onend = finishSpeech;
            utterance.onerror = finishSpeech;

            const safetyMs = Math.min(Math.max(textToSpeak.length * 95, 4500), 16000);
            ttsSafetyTimer = setTimeout(finishSpeech, safetyMs);
            window.speechSynthesis.speak(utterance);
        } catch (err) {
            finishSpeech();
        }
    }

    function updateMicUI() {
        const isSingle = micMode === "single";
        const isLive = micMode === "live";
        const anyActive = isSingle || isLive;

        if (micButton) {
            micButton.classList.toggle("is-listening", isSingle);
            micButton.setAttribute("aria-pressed", String(isSingle));
        }
        if (micButtonLabel) {
            micButtonLabel.textContent = isSingle ? "Listening..." : "Speak";
        }

        if (liveMicButton) {
            liveMicButton.classList.toggle("is-live", isLive);
            liveMicButton.setAttribute("aria-pressed", String(isLive));
        }
        if (liveMicLabel) {
            liveMicLabel.textContent = isLive ? "Live ON — Stop" : "Live Mic";
        }

        if (voiceStatus) {
            voiceStatus.classList.toggle("is-listening", anyActive);
        }

        if (modeIndicator) {
            modeIndicator.textContent = isLive
                ? "Live Continuous"
                : isSingle
                ? "Single Speak"
                : "Voice or Text";
        }

        if (statusBadge && statusText) {
            statusBadge.classList.toggle("is-live", !isSpeaking && isLive);
            statusBadge.classList.toggle("is-single", !isSpeaking && isSingle);
            statusBadge.classList.toggle("is-speaking", isSpeaking);
            statusText.textContent = isSpeaking
                ? "Gemini Speaking"
                : isLive
                ? "Live Mic ON"
                : isSingle
                ? "Listening"
                : "Voice Ready";
        }
    }

    function renderAssistantResponse(data) {
        responseSlot.textContent = "";

        if (!data || !data.response) {
            return;
        }

        const card = document.createElement("div");
        card.className = "response";
        card.setAttribute("role", "status");

        const header = document.createElement("div");
        header.className = "response-header";

        const iconWrap = document.createElement("span");
        iconWrap.className = "response-icon";
        iconWrap.setAttribute("aria-hidden", "true");
        iconWrap.innerHTML =
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
            '<path d="M12 3l1.912 5.813a2 2 0 0 0 1.275 1.275L21 12l-5.813 1.912a2 2 0 0 0-1.275 1.275L12 21l-1.912-5.813a2 2 0 0 0-1.275-1.275L3 12l5.813-1.912a2 2 0 0 0 1.275-1.275L12 3z"/>' +
            "</svg>";

        const title = document.createElement("span");
        title.className = "response-title";
        title.textContent = data.ai_provider === "gemini"
            ? "RemindAI \u2022 Gemini"
            : "RemindAI Assistant";

        header.appendChild(iconWrap);
        header.appendChild(title);
        card.appendChild(header);

        const message = document.createElement("p");
        message.className = "response-message";
        message.textContent = data.response;
        card.appendChild(message);

        if (Array.isArray(data.quick_options) && data.quick_options.length > 0) {
            const group = document.createElement("div");
            group.className = "quick-options";
            group.setAttribute("role", "group");
            group.setAttribute("aria-label", "Quick reply options");

            data.quick_options.forEach(function (opt) {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "quick-option-btn quick-option-" + (opt.variant || "choice");
                btn.dataset.value = opt.value;
                btn.textContent = opt.label;
                group.appendChild(btn);
            });

            card.appendChild(group);
        }

        responseSlot.appendChild(card);
    }

    function createReminderCard(item) {
        const variant = item.badge_variant || item.status || "pending";
        const card = document.createElement("li");
        card.className = "reminder-card status-" + variant;
        card.dataset.id = String(item.id);
        card.dataset.title = item.title || "";
        card.dataset.eventLocal = item.event_datetime_local || "";
        card.dataset.advanceMinutes = String(item.advance_notice_minutes ?? 0);
        card.dataset.editUrl = item.edit_url || "";
        card.dataset.deleteUrl = item.delete_url || "";

        const top = document.createElement("div");
        top.className = "reminder-card-top";

        const title = document.createElement("h3");
        title.className = "reminder-title";
        title.textContent = item.title;

        const status = document.createElement("span");
        status.className = "reminder-status status-badge-" + variant;
        status.textContent = item.status_label || item.status || "Pending";

        top.appendChild(title);
        top.appendChild(status);
        card.appendChild(top);

        const meta = document.createElement("div");
        meta.className = "reminder-meta";

        const row1 = document.createElement("div");
        row1.className = "meta-row";
        const label1 = document.createElement("span");
        label1.className = "meta-label";
        label1.textContent = "Call at";
        const val1 = document.createElement("span");
        val1.className = "meta-value";
        val1.textContent = item.reminder_time;
        row1.appendChild(label1);
        row1.appendChild(val1);

        const row2 = document.createElement("div");
        row2.className = "meta-row";
        const label2 = document.createElement("span");
        label2.className = "meta-label";
        label2.textContent = "Event";
        const val2 = document.createElement("span");
        val2.className = "meta-value";
        val2.textContent = item.event_time;
        row2.appendChild(label2);
        row2.appendChild(val2);

        meta.appendChild(row1);
        meta.appendChild(row2);
        card.appendChild(meta);

        const footer = document.createElement("div");
        footer.className = "reminder-card-footer";

        const tags = document.createElement("div");
        tags.className = "reminder-tags";

        const noticeTag = document.createElement("span");
        noticeTag.className = "reminder-tag";
        noticeTag.textContent = item.notice_label;

        const methodTag = document.createElement("span");
        methodTag.className = "reminder-tag tag-" + (item.input_method || "text");
        methodTag.textContent = item.input_method_label || item.input_method || "Text";

        const langTag = document.createElement("span");
        const langCode = item.language === "hi" ? "hi" : "en";
        langTag.className = "reminder-tag tag-lang-" + langCode;
        langTag.textContent = item.language_label || (langCode === "hi" ? "Hindi Call" : "English Call");

        tags.appendChild(noticeTag);
        tags.appendChild(methodTag);
        tags.appendChild(langTag);

        const actions = document.createElement("div");
        actions.className = "reminder-card-actions";

        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "card-action-btn card-edit-btn";
        editBtn.title = "Edit reminder time";
        editBtn.innerHTML =
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
            '<path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 1 1 3 3L7 19l-4 1 1-4Z"/>' +
            "</svg><span>Edit</span>";

        const deleteBtn = document.createElement("button");
        deleteBtn.type = "button";
        deleteBtn.className = "card-action-btn card-delete-btn";
        deleteBtn.title = "Delete scheduled reminder";
        deleteBtn.innerHTML =
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
            '<polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>' +
            "</svg><span>Delete</span>";

        actions.appendChild(editBtn);
        actions.appendChild(deleteBtn);

        footer.appendChild(tags);
        footer.appendChild(actions);
        card.appendChild(footer);

        return card;
    }

    function createReminderSection(titleText, sectionVariant, sectionItems, emptyTitle, emptySubtitle) {
        const section = document.createElement("section");
        section.className = "reminders-section";
        section.setAttribute("aria-label", titleText);

        const headingRow = document.createElement("div");
        headingRow.className = "section-heading-row";

        const titleEl = document.createElement("span");
        titleEl.className = "section-title section-title-" + sectionVariant;
        titleEl.textContent = titleText;

        const countEl = document.createElement("span");
        countEl.className =
            sectionVariant === "happened" ? "section-count section-count-happened" : "section-count";
        countEl.textContent = String(sectionItems.length);

        headingRow.appendChild(titleEl);
        headingRow.appendChild(countEl);
        section.appendChild(headingRow);

        if (sectionItems.length > 0) {
            const list = document.createElement("ul");
            list.className = "reminder-items";
            sectionItems.forEach(function (item) {
                list.appendChild(createReminderCard(item));
            });
            section.appendChild(list);
        } else if (emptyTitle) {
            const empty = document.createElement("div");
            empty.className = "reminders-empty section-empty";

            const title = document.createElement("p");
            title.className = "empty-title";
            title.textContent = emptyTitle;

            const subtitle = document.createElement("p");
            subtitle.className = "empty-subtitle";
            subtitle.textContent = emptySubtitle || "";

            empty.appendChild(title);
            empty.appendChild(subtitle);
            section.appendChild(empty);
        }

        return section;
    }

    function getDomSnapshotSignature() {
        if (!remindersList) {
            return "";
        }
        const cards = remindersList.querySelectorAll(".reminder-card");
        return Array.from(cards)
            .map(function (card) {
                const sectionEl = card.closest(".reminders-section");
                const isHappened = Boolean(
                    sectionEl && sectionEl.querySelector(".section-title-happened")
                );
                const statusEl = card.querySelector(".reminder-status");
                const metaVals = card.querySelectorAll(".meta-value");
                return [
                    card.dataset.id || "",
                    isHappened ? "happened" : "upcoming",
                    card.dataset.title || "",
                    statusEl ? statusEl.textContent.trim() : "",
                    metaVals[0] ? metaVals[0].textContent.trim() : "",
                    metaVals[1] ? metaVals[1].textContent.trim() : "",
                    card.dataset.eventLocal || "",
                    card.dataset.advanceMinutes || "0",
                ].join("|");
            })
            .join(";;");
    }

    function getItemsSignature(items) {
        return items
            .map(function (item) {
                return [
                    String(item.id || ""),
                    item.is_upcoming ? "upcoming" : "happened",
                    item.title || "",
                    (item.status_label || item.status || "Pending").trim(),
                    (item.reminder_time || "").trim(),
                    (item.event_time || "").trim(),
                    item.event_datetime_local || "",
                    String(item.advance_notice_minutes ?? 0),
                ].join("|");
            })
            .join(";;");
    }

    let lastRemindersSignature = remindersList ? getDomSnapshotSignature() : "";
    let lastKnownItems = [];
    let isRefreshingReminders = false;
    let pollTimerId = null;

    function computeNextPollDelayMs(items) {
        const nowMs = Date.now();
        const hasImminent = Array.isArray(items) && items.some(function (item) {
            if (!item || !item.is_upcoming || !item.reminder_datetime_iso) {
                return false;
            }
            const remMs = Date.parse(item.reminder_datetime_iso);
            if (Number.isNaN(remMs)) {
                return false;
            }
            const diffMin = (remMs - nowMs) / 60000;
            return diffMin <= 15 && diffMin >= -15;
        });
        return hasImminent ? 5000 : 30000;
    }

    function scheduleNextPoll(delayMs) {
        if (pollTimerId) {
            clearTimeout(pollTimerId);
            pollTimerId = null;
        }
        if (!remindersList || !remindersList.dataset.recentUrl) {
            return;
        }
        pollTimerId = setTimeout(refreshRecentReminders, delayMs);
    }

    function renderRecentReminders(items) {
        if (!remindersList || !Array.isArray(items)) {
            return;
        }

        lastKnownItems = items;
        if (document.visibilityState === "visible") {
            scheduleNextPoll(computeNextPollDelayMs(items));
        }

        const nextSignature = getItemsSignature(items);
        if (nextSignature === lastRemindersSignature) {
            return;
        }

        const prevScrollTop = remindersList.scrollTop;
        lastRemindersSignature = nextSignature;

        const upcomingItems = items.filter(function (item) {
            return Boolean(item && item.is_upcoming);
        });
        const happenedItems = items.filter(function (item) {
            return Boolean(item && !item.is_upcoming);
        });

        if (remindersCount) {
            remindersCount.textContent = String(upcomingItems.length);
        }

        remindersList.textContent = "";

        remindersList.appendChild(
            createReminderSection(
                "Upcoming Events",
                "upcoming",
                upcomingItems,
                "No upcoming events",
                "No new event scheduled right now. Add a reminder on the left to schedule a call."
            )
        );

        if (happenedItems.length > 0) {
            remindersList.appendChild(
                createReminderSection("Event Happened", "happened", happenedItems, "", "")
            );
        }

        remindersList.scrollTop = prevScrollTop;
    }

    function setRemindersFeedback(message, isError) {
        if (!remindersFeedback) {
            return;
        }
        remindersFeedback.textContent = message || "";
        remindersFeedback.classList.toggle("is-error", Boolean(isError));
    }

    function closeInlinePanels() {
        if (!remindersList) {
            return;
        }
        remindersList.querySelectorAll(".card-edit-form, .card-delete-confirm").forEach(function (el) {
            el.remove();
        });
    }

    function openEditForm(card) {
        closeInlinePanels();

        const editForm = document.createElement("form");
        editForm.className = "card-edit-form";

        const titleField = document.createElement("label");
        titleField.className = "card-field";
        const titleLabel = document.createElement("span");
        titleLabel.className = "card-field-label";
        titleLabel.textContent = "Reminder Title";
        const titleInput = document.createElement("input");
        titleInput.type = "text";
        titleInput.name = "title";
        titleInput.className = "card-field-input";
        titleInput.value = card.dataset.title || "";
        titleInput.required = true;
        titleField.appendChild(titleLabel);
        titleField.appendChild(titleInput);

        const grid = document.createElement("div");
        grid.className = "card-edit-grid";

        const dtField = document.createElement("label");
        dtField.className = "card-field";
        const dtLabel = document.createElement("span");
        dtLabel.className = "card-field-label";
        dtLabel.textContent = "Event Date & Time";
        const dtInput = document.createElement("input");
        dtInput.type = "datetime-local";
        dtInput.name = "event_datetime";
        dtInput.className = "card-field-input";
        dtInput.value = card.dataset.eventLocal || "";
        dtInput.required = true;
        dtField.appendChild(dtLabel);
        dtField.appendChild(dtInput);

        const advField = document.createElement("label");
        advField.className = "card-field";
        const advLabel = document.createElement("span");
        advLabel.className = "card-field-label";
        advLabel.textContent = "Call Before (min)";
        const advInput = document.createElement("input");
        advInput.type = "number";
        advInput.name = "advance_notice_minutes";
        advInput.min = "0";
        advInput.step = "1";
        advInput.className = "card-field-input";
        advInput.value = card.dataset.advanceMinutes || "0";
        advInput.required = true;
        advField.appendChild(advLabel);
        advField.appendChild(advInput);

        grid.appendChild(dtField);
        grid.appendChild(advField);

        const errorMsg = document.createElement("p");
        errorMsg.className = "card-edit-error";

        const btnRow = document.createElement("div");
        btnRow.className = "card-inline-actions";

        const saveBtn = document.createElement("button");
        saveBtn.type = "submit";
        saveBtn.className = "card-save-btn";
        saveBtn.textContent = "Save Changes";

        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "card-cancel-btn";
        cancelBtn.textContent = "Cancel";

        btnRow.appendChild(saveBtn);
        btnRow.appendChild(cancelBtn);

        editForm.appendChild(titleField);
        editForm.appendChild(grid);
        editForm.appendChild(errorMsg);
        editForm.appendChild(btnRow);

        card.appendChild(editForm);
        dtInput.focus();
    }

    function openDeleteConfirm(card) {
        closeInlinePanels();

        const box = document.createElement("div");
        box.className = "card-delete-confirm";

        const prompt = document.createElement("p");
        prompt.className = "card-delete-prompt";
        prompt.textContent = "Delete this reminder schedule?";

        const btnRow = document.createElement("div");
        btnRow.className = "card-inline-actions";

        const confirmBtn = document.createElement("button");
        confirmBtn.type = "button";
        confirmBtn.className = "card-confirm-delete-btn";
        confirmBtn.textContent = "Confirm Delete";

        const cancelBtn = document.createElement("button");
        cancelBtn.type = "button";
        cancelBtn.className = "card-cancel-btn";
        cancelBtn.textContent = "Cancel";

        btnRow.appendChild(confirmBtn);
        btnRow.appendChild(cancelBtn);
        box.appendChild(prompt);
        box.appendChild(btnRow);
        card.appendChild(box);
    }

    if (phoneEditToggle && phoneForm) {
        phoneEditToggle.addEventListener("click", function () {
            phoneForm.classList.toggle("is-hidden");
            if (!phoneForm.classList.contains("is-hidden") && phoneInput) {
                phoneInput.focus();
            }
        });
    }

    if (phoneCancelBtn && phoneForm) {
        phoneCancelBtn.addEventListener("click", function () {
            phoneForm.classList.add("is-hidden");
        });
    }

    function handleAuthRedirect(res) {
        if (res.status === 401) {
            window.location.href = "/login/";
            return true;
        }
        if (res.redirected) {
            window.location.href = res.url;
            return true;
        }
        return false;
    }

    if (phoneForm) {
        phoneForm.addEventListener("submit", async function (event) {
            event.preventDefault();
            if (phoneSaveBtn) {
                phoneSaveBtn.disabled = true;
            }
            const body = new FormData(phoneForm);
            try {
                const res = await fetch(phoneForm.action, {
                    method: "POST",
                    headers: { "X-Requested-With": "XMLHttpRequest" },
                    body: body,
                });
                if (handleAuthRedirect(res)) {
                    return;
                }
                const data = await res.json();
                if (!res.ok || !data.ok) {
                    setRemindersFeedback(data.error || "Could not save phone number.", true);
                    return;
                }
                if (phoneDisplay) {
                    phoneDisplay.textContent = data.phone_number;
                }
                if (phoneEditToggle) {
                    phoneEditToggle.textContent = "Change";
                }
                phoneForm.classList.add("is-hidden");
                if (Array.isArray(data.recent_reminders)) {
                    renderRecentReminders(data.recent_reminders);
                }
                setRemindersFeedback(data.message || "Call phone number saved.", false);
            } catch (err) {
                setRemindersFeedback("Failed to save phone number. Please try again.", true);
            } finally {
                if (phoneSaveBtn) {
                    phoneSaveBtn.disabled = false;
                }
            }
        });
    }

    if (remindersList) {
        remindersList.addEventListener("click", async function (event) {
            const editBtn = event.target.closest(".card-edit-btn");
            if (editBtn) {
                const card = editBtn.closest(".reminder-card");
                if (card) {
                    openEditForm(card);
                }
                return;
            }

            const deleteBtn = event.target.closest(".card-delete-btn");
            if (deleteBtn) {
                const card = deleteBtn.closest(".reminder-card");
                if (card) {
                    openDeleteConfirm(card);
                }
                return;
            }

            const cancelBtn = event.target.closest(".card-cancel-btn");
            if (cancelBtn) {
                closeInlinePanels();
                return;
            }

            const confirmDeleteBtn = event.target.closest(".card-confirm-delete-btn");
            if (confirmDeleteBtn) {
                const card = confirmDeleteBtn.closest(".reminder-card");
                if (!card || !card.dataset.deleteUrl) {
                    return;
                }
                confirmDeleteBtn.disabled = true;
                const csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
                const body = new FormData();
                if (csrfInput) {
                    body.append("csrfmiddlewaretoken", csrfInput.value);
                }
                try {
                    const res = await fetch(card.dataset.deleteUrl, {
                        method: "POST",
                        headers: { "X-Requested-With": "XMLHttpRequest" },
                        body: body,
                    });
                    if (handleAuthRedirect(res)) {
                        return;
                    }
                    const data = await res.json();
                    if (!res.ok || !data.ok) {
                        setRemindersFeedback(data.error || "Could not delete reminder.", true);
                        confirmDeleteBtn.disabled = false;
                        return;
                    }
                    renderRecentReminders(data.recent_reminders);
                    setRemindersFeedback(data.message || "Reminder deleted.", false);
                } catch (err) {
                    setRemindersFeedback("Failed to delete reminder. Please try again.", true);
                    confirmDeleteBtn.disabled = false;
                }
            }
        });

        remindersList.addEventListener("submit", async function (event) {
            const editForm = event.target.closest(".card-edit-form");
            if (!editForm) {
                return;
            }
            event.preventDefault();

            const card = editForm.closest(".reminder-card");
            if (!card || !card.dataset.editUrl) {
                return;
            }

            const saveBtn = editForm.querySelector(".card-save-btn");
            const errorEl = editForm.querySelector(".card-edit-error");
            if (saveBtn) {
                saveBtn.disabled = true;
            }
            if (errorEl) {
                errorEl.textContent = "";
            }

            const csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
            const body = new FormData(editForm);
            if (csrfInput) {
                body.append("csrfmiddlewaretoken", csrfInput.value);
            }

            try {
                const res = await fetch(card.dataset.editUrl, {
                    method: "POST",
                    headers: { "X-Requested-With": "XMLHttpRequest" },
                    body: body,
                });
                if (handleAuthRedirect(res)) {
                    return;
                }
                const data = await res.json();
                if (!res.ok || !data.ok) {
                    if (errorEl) {
                        errorEl.textContent = data.error || "Could not update reminder.";
                    }
                    if (saveBtn) {
                        saveBtn.disabled = false;
                    }
                    return;
                }
                renderRecentReminders(data.recent_reminders);
                setRemindersFeedback(data.message || "Reminder updated.", false);
            } catch (err) {
                if (errorEl) {
                    errorEl.textContent = "Failed to save changes. Please try again.";
                }
                if (saveBtn) {
                    saveBtn.disabled = false;
                }
            }
        });
    }

    async function submitCommand(commandText, method) {
        const trimmed = (commandText || "").trim();
        if (!trimmed || isSubmitting) {
            return;
        }

        if (interimFlushTimer) {
            clearTimeout(interimFlushTimer);
            interimFlushTimer = null;
        }
        unsubmittedInterim = "";
        stopSpeaking();

        isSubmitting = true;
        if (submitButton) {
            submitButton.disabled = true;
        }

        const csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
        const formData = new FormData();
        formData.append("command", trimmed);
        formData.append("input_method", method || inputMethod.value || "text");
        formData.append("voice_lang", getSelectedVoiceLang());
        if (csrfInput) {
            formData.append("csrfmiddlewaretoken", csrfInput.value);
        }

        committedText = "";
        commandInput.value = "";
        inputMethod.value = micMode !== "idle" ? "voice" : "text";

        try {
            const response = await fetch(window.location.href, {
                method: "POST",
                headers: {
                    "X-Requested-With": "XMLHttpRequest",
                },
                body: formData,
            });

            if (handleAuthRedirect(response)) {
                return;
            }

            if (!response.ok) {
                throw new Error("Server returned " + response.status);
            }

            const data = await response.json();
            renderAssistantResponse(data);
            renderRecentReminders(data.recent_reminders);

            if (micMode === "live" && voiceStatus) {
                voiceStatus.textContent = isVoiceReplyEnabled()
                    ? "Live Mic ON — Gemini replying..."
                    : isAutoProceedEnabled()
                    ? "Live Mic ON — Speak your next command anytime."
                    : "Live Mic ON — Continue speaking or tap an option.";
            }

            speakAssistantReply(data);
        } catch (err) {
            if (voiceStatus) {
                voiceStatus.textContent = "Could not process request. Please try again.";
            }
            if (!commandInput.value) {
                commandInput.value = trimmed;
                committedText = trimmed;
            }
        } finally {
            isSubmitting = false;
            if (submitButton) {
                submitButton.disabled = false;
            }
            if (pendingAutoSubmit && isAutoProceedEnabled() && committedText.trim()) {
                pendingAutoSubmit = false;
                submitCommand(committedText, "voice");
            }
        }
    }

    form.addEventListener("submit", function (event) {
        event.preventDefault();
        submitCommand(commandInput.value, inputMethod.value || "text");
    });

    commandInput.addEventListener("keydown", function (event) {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
            event.preventDefault();
            submitCommand(commandInput.value, inputMethod.value || "text");
        }
    });

    commandInput.addEventListener("input", function () {
        stopSpeaking();
        committedText = commandInput.value;
        unsubmittedInterim = "";
        inputMethod.value = "text";
    });

    responseSlot.addEventListener("click", function (event) {
        const optionBtn = event.target.closest(".quick-option-btn");
        if (!optionBtn) {
            return;
        }
        const value = optionBtn.dataset.value;
        if (value) {
            submitCommand(value, "text");
        }
    });

    document.querySelectorAll(".example-chip[data-example]").forEach(function (chip) {
        chip.addEventListener("click", function () {
            const example = chip.dataset.example || "";
            commandInput.value = example;
            committedText = example;
            inputMethod.value = "text";
            commandInput.focus();
            if (isAutoProceedEnabled()) {
                submitCommand(example, "text");
            }
        });
    });

    async function refreshRecentReminders() {
        if (!remindersList || !remindersList.dataset.recentUrl || isRefreshingReminders) {
            return;
        }
        if (document.visibilityState === "hidden") {
            return;
        }
        if (remindersList.querySelector(".card-edit-form, .card-delete-confirm")) {
            scheduleNextPoll(10000);
            return;
        }

        isRefreshingReminders = true;
        try {
            const res = await fetch(remindersList.dataset.recentUrl, {
                cache: "no-store",
                headers: { "X-Requested-With": "XMLHttpRequest" },
            });
            if (handleAuthRedirect(res) || !res.ok) {
                return;
            }
            const data = await res.json();
            if (data && data.ok && Array.isArray(data.recent_reminders)) {
                renderRecentReminders(data.recent_reminders);
            }
        } catch (err) {
            // Silently ignore transient poll failures
        } finally {
            isRefreshingReminders = false;
            if (document.visibilityState === "visible") {
                scheduleNextPoll(computeNextPollDelayMs(lastKnownItems));
            }
        }
    }

    if (remindersList && remindersList.dataset.recentUrl) {
        scheduleNextPoll(30000);
        document.addEventListener("visibilitychange", function () {
            if (document.visibilityState === "visible") {
                refreshRecentReminders();
            } else if (pollTimerId) {
                clearTimeout(pollTimerId);
                pollTimerId = null;
            }
        });
    }

    let mediaRecorder = null;
    let audioChunks = [];
    let audioStream = null;
    let audioStopTimer = null;
    let silencePollTimer = null;
    let audioContext = null;
    let isRecordingAudio = false;
    let speechDetected = false;
    let recordingStartedAt = 0;
    let aiAudioSessionActive = false;
    let aiAudioCancelledByUser = false;

    function cleanupAudioStream() {
        if (audioStopTimer) {
            clearTimeout(audioStopTimer);
            audioStopTimer = null;
        }
        if (silencePollTimer) {
            clearInterval(silencePollTimer);
            silencePollTimer = null;
        }
        if (audioContext) {
            try {
                audioContext.close();
            } catch (err) {
                // Ignore AudioContext close error
            }
            audioContext = null;
        }
        if (audioStream) {
            audioStream.getTracks().forEach(function (track) {
                track.stop();
            });
            audioStream = null;
        }
    }

    function updateGeminiAudioUI(recording, sending, speakingLabel) {
        if (!geminiAudioBtn || !geminiAudioLabel) {
            return;
        }
        geminiAudioBtn.classList.toggle("is-recording", Boolean(recording));
        geminiAudioBtn.setAttribute("aria-pressed", String(Boolean(recording)));
        geminiAudioBtn.disabled = Boolean(sending);
        if (sending) {
            geminiAudioLabel.textContent = "Gemini Thinking...";
        } else if (recording) {
            geminiAudioLabel.textContent = "Listening... (Stop)";
        } else if (speakingLabel) {
            geminiAudioLabel.textContent = speakingLabel;
        } else {
            geminiAudioLabel.textContent = "AI Audio";
        }
    }

    function startSilenceMonitor(stream, isAutoTurn) {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) {
            return;
        }
        try {
            audioContext = new AudioCtx();
            const source = audioContext.createMediaStreamSource(stream);
            const analyser = audioContext.createAnalyser();
            analyser.fftSize = 1024;
            source.connect(analyser);
            const samples = new Uint8Array(analyser.fftSize);
            let lastSpeechAt = Date.now();

            silencePollTimer = setInterval(function () {
                if (!isRecordingAudio || !mediaRecorder || mediaRecorder.state !== "recording") {
                    return;
                }
                analyser.getByteTimeDomainData(samples);
                let sumSquares = 0;
                for (let i = 0; i < samples.length; i += 1) {
                    const normalized = (samples[i] - 128) / 128;
                    sumSquares += normalized * normalized;
                }
                const rms = Math.sqrt(sumSquares / samples.length);
                const now = Date.now();
                const elapsed = now - recordingStartedAt;

                if (elapsed >= 350 && rms > 0.024) {
                    speechDetected = true;
                    lastSpeechAt = now;
                }

                if (speechDetected && elapsed >= 750 && now - lastSpeechAt >= 1250) {
                    isRecordingAudio = false;
                    updateGeminiAudioUI(false, true);
                    try {
                        mediaRecorder.stop();
                    } catch (err) {
                        cleanupAudioStream();
                        updateGeminiAudioUI(false, false);
                    }
                    return;
                }

                if (isAutoTurn && !speechDetected && elapsed >= 7500) {
                    aiAudioCancelledByUser = true;
                    aiAudioSessionActive = false;
                    isRecordingAudio = false;
                    try {
                        mediaRecorder.stop();
                    } catch (err) {
                        cleanupAudioStream();
                        updateGeminiAudioUI(false, false);
                    }
                }
            }, 80);
        } catch (err) {
            // Gracefully fall back without Web Audio silence detection
        }
    }

    async function sendAudioToGemini(blob, mimeType) {
        if (!geminiAudioBtn || !geminiAudioBtn.dataset.audioUrl) {
            return;
        }
        updateGeminiAudioUI(false, true);
        if (voiceStatus) {
            voiceStatus.textContent = "Sending voice audio directly to Gemini AI...";
        }
        const formData = new FormData();
        const csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
        if (csrfInput) {
            formData.append("csrfmiddlewaretoken", csrfInput.value);
        }
        const ext = (mimeType || "").includes("mp4")
            ? "m4a"
            : (mimeType || "").includes("ogg")
            ? "ogg"
            : "webm";
        formData.append("audio", blob, "voice-command." + ext);
        formData.append("voice_lang", getSelectedVoiceLang());

        try {
            const res = await fetch(geminiAudioBtn.dataset.audioUrl, {
                method: "POST",
                headers: { "X-Requested-With": "XMLHttpRequest" },
                body: formData,
            });
            if (handleAuthRedirect(res)) {
                aiAudioSessionActive = false;
                updateGeminiAudioUI(false, false);
                return;
            }
            const data = await res.json();
            if (!res.ok || !data.ok) {
                aiAudioSessionActive = false;
                updateGeminiAudioUI(false, false);
                if (voiceStatus) {
                    voiceStatus.textContent = (data && data.error) || "Gemini audio failed. Try Speak or Live Mic.";
                }
                return;
            }
            if (voiceStatus) {
                voiceStatus.textContent = data.transcript
                    ? 'Gemini heard: "' + data.transcript + '"'
                    : "Gemini audio processed.";
            }
            renderAssistantResponse(data);
            renderRecentReminders(data.recent_reminders);

            const shouldContinue = Boolean(
                aiAudioSessionActive &&
                !data.scheduled &&
                (
                    data.intent === "greeting" ||
                    data.intent === "ask_datetime" ||
                    data.stage === "advance_notice" ||
                    data.stage === "confirm"
                )
            );

            updateGeminiAudioUI(false, false, isVoiceReplyEnabled() ? "Gemini Speaking..." : null);
            speakAssistantReply(data, function () {
                if (shouldContinue && aiAudioSessionActive && !isRecordingAudio) {
                    startGeminiAudioCapture(true);
                } else {
                    aiAudioSessionActive = false;
                    updateGeminiAudioUI(false, false);
                }
            });
        } catch (err) {
            aiAudioSessionActive = false;
            updateGeminiAudioUI(false, false);
            if (voiceStatus) {
                voiceStatus.textContent = "Could not send audio to Gemini. Please try again.";
            }
        }
    }

    async function startGeminiAudioCapture(isAutoTurn) {
        if (micMode !== "idle" && typeof stopVoiceRef === "function") {
            stopVoiceRef();
        }
        stopSpeaking();
        aiAudioCancelledByUser = false;

        try {
            audioStream = await navigator.mediaDevices.getUserMedia({ audio: true });
            const preferredTypes = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"];
            let chosenType = "";
            for (let i = 0; i < preferredTypes.length; i += 1) {
                if (MediaRecorder.isTypeSupported(preferredTypes[i])) {
                    chosenType = preferredTypes[i];
                    break;
                }
            }
            audioChunks = [];
            speechDetected = false;
            recordingStartedAt = Date.now();
            mediaRecorder = chosenType
                ? new MediaRecorder(audioStream, { mimeType: chosenType })
                : new MediaRecorder(audioStream);

            mediaRecorder.ondataavailable = function (ev) {
                if (ev.data && ev.data.size > 0) {
                    audioChunks.push(ev.data);
                }
            };

            mediaRecorder.onstop = function () {
                const finalMime = (mediaRecorder && mediaRecorder.mimeType) || chosenType || "audio/webm";
                const blob = new Blob(audioChunks, { type: finalMime });
                cleanupAudioStream();
                isRecordingAudio = false;

                if (aiAudioCancelledByUser) {
                    aiAudioCancelledByUser = false;
                    updateGeminiAudioUI(false, false);
                    if (voiceStatus) {
                        voiceStatus.textContent = "AI Audio stopped.";
                    }
                    return;
                }
                if (!blob || blob.size < 256) {
                    aiAudioSessionActive = false;
                    updateGeminiAudioUI(false, false);
                    if (voiceStatus) {
                        voiceStatus.textContent = "Recording was too short. Tap AI Audio and speak again.";
                    }
                    return;
                }
                sendAudioToGemini(blob, finalMime);
            };

            isRecordingAudio = true;
            updateGeminiAudioUI(true, false);
            if (voiceStatus) {
                voiceStatus.textContent = isAutoTurn
                    ? "Listening... Tell me your event, date & time (auto-sends when you pause)."
                    : "Listening hands-free for Gemini... Say 'Hi' or speak your reminder (auto-sends on pause).";
            }
            mediaRecorder.start();
            startSilenceMonitor(audioStream, Boolean(isAutoTurn));
            audioStopTimer = setTimeout(function () {
                if (isRecordingAudio && mediaRecorder && mediaRecorder.state === "recording") {
                    isRecordingAudio = false;
                    mediaRecorder.stop();
                }
            }, 15000);
        } catch (err) {
            cleanupAudioStream();
            isRecordingAudio = false;
            aiAudioSessionActive = false;
            updateGeminiAudioUI(false, false);
            if (voiceStatus) {
                voiceStatus.textContent = "Microphone permission is required for AI Audio recording.";
            }
        }
    }

    if (geminiAudioBtn) {
        const supportsAudioRec = Boolean(
            navigator.mediaDevices &&
            navigator.mediaDevices.getUserMedia &&
            window.MediaRecorder
        );
        if (!supportsAudioRec) {
            geminiAudioBtn.disabled = true;
            geminiAudioBtn.title = "Audio recording is not supported in this browser";
        } else {
            geminiAudioBtn.addEventListener("click", function () {
                if (isRecordingAudio && mediaRecorder) {
                    const elapsed = Date.now() - recordingStartedAt;
                    if (elapsed < 550 && !speechDetected) {
                        aiAudioCancelledByUser = true;
                        aiAudioSessionActive = false;
                    } else {
                        aiAudioCancelledByUser = false;
                    }
                    isRecordingAudio = false;
                    updateGeminiAudioUI(false, !aiAudioCancelledByUser);
                    try {
                        mediaRecorder.stop();
                    } catch (err) {
                        cleanupAudioStream();
                        updateGeminiAudioUI(false, false);
                    }
                    return;
                }

                if (aiAudioSessionActive || isSpeaking) {
                    aiAudioSessionActive = false;
                    aiAudioCancelledByUser = true;
                    stopSpeaking();
                    updateGeminiAudioUI(false, false);
                    if (voiceStatus) {
                        voiceStatus.textContent = "AI Audio stopped.";
                    }
                    return;
                }

                aiAudioSessionActive = true;
                startGeminiAudioCapture(false);
            });
        }
    }

    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

    if (!SpeechRecognition) {
        if (micButton) {
            micButton.disabled = true;
        }
        if (liveMicButton) {
            liveMicButton.disabled = true;
        }
        if (voiceStatus) {
            voiceStatus.textContent = "Speech recognition is not supported in this browser.";
        }
        return;
    }

    const recognition = new SpeechRecognition();
    recognitionRef = recognition;
    recognition.lang = getSelectedVoiceLang();
    recognition.continuous = false;
    recognition.interimResults = true;

    if (voiceLangSelect) {
        voiceLangSelect.addEventListener("change", function () {
            const lang = getSelectedVoiceLang();
            localStorage.setItem(VOICE_LANG_STORAGE_KEY, lang);
            recognition.lang = lang;
            if (micMode !== "idle") {
                const activeMode = micMode;
                startMode(activeMode);
            }
        });
    }

    function startRecognitionSafely() {
        if (micMode === "idle" || isRecognizing || isSpeaking) {
            return;
        }
        nextResultIndex = 0;
        recognition.continuous = micMode === "live";
        recognition.interimResults = true;
        try {
            recognition.start();
        } catch (err) {
            // Ignore InvalidStateError if browser is still transitioning
        }
    }

    startRecognitionRef = startRecognitionSafely;

    function stopVoice(statusMessage) {
        pendingMode = null;
        micMode = "idle";
        unsubmittedInterim = "";
        if (restartTimer) {
            clearTimeout(restartTimer);
            restartTimer = null;
        }
        if (interimFlushTimer) {
            clearTimeout(interimFlushTimer);
            interimFlushTimer = null;
        }
        updateMicUI();
        try {
            recognition.stop();
        } catch (err) {
            // Ignore if already stopped
        }
        if (voiceStatus && statusMessage) {
            voiceStatus.textContent = statusMessage;
        }
    }

    stopVoiceRef = stopVoice;

    function startMode(targetMode) {
        stopSpeaking();
        if (aiAudioSessionActive && isRecordingAudio && mediaRecorder) {
            aiAudioCancelledByUser = true;
            aiAudioSessionActive = false;
            isRecordingAudio = false;
            try {
                mediaRecorder.stop();
            } catch (err) {
                cleanupAudioStream();
            }
        }
        if (restartTimer) {
            clearTimeout(restartTimer);
            restartTimer = null;
        }
        if (interimFlushTimer) {
            clearTimeout(interimFlushTimer);
            interimFlushTimer = null;
        }
        consecutiveErrors = 0;
        unsubmittedInterim = "";
        committedText = commandInput.value.trim();
        inputMethod.value = "voice";

        if (isRecognizing) {
            pendingMode = targetMode;
            micMode = "idle";
            updateMicUI();
            try {
                recognition.stop();
            } catch (err) {
                // onend will start pendingMode
            }
            return;
        }

        micMode = targetMode;
        pendingMode = null;
        updateMicUI();

        if (voiceStatus) {
            if (targetMode === "live") {
                voiceStatus.textContent = isAutoProceedEnabled()
                    ? "Live Mic ON (Auto-Proceed ON)... Say 'Hi' or speak your reminder."
                    : "Live Mic ON — Speak to type continuously.";
            } else {
                voiceStatus.textContent = isAutoProceedEnabled()
                    ? "Speak now (Auto-Proceed ON)... Say 'Hi' or your reminder."
                    : "Listening... Speak your command.";
            }
        }

        startRecognitionSafely();
    }

    if (micButton) {
        micButton.addEventListener("click", function () {
            if (micMode === "single") {
                stopVoice("Speak stopped.");
                return;
            }
            startMode("single");
        });
    }

    if (liveMicButton) {
        liveMicButton.addEventListener("click", function () {
            if (micMode === "live") {
                stopSpeaking();
                stopVoice("Live Mic paused.");
                return;
            }
            startMode("live");
        });
    }

    recognition.onstart = function () {
        isRecognizing = true;
        nextResultIndex = 0;
        consecutiveErrors = 0;
        updateMicUI();
    };

    recognition.onresult = function (event) {
        consecutiveErrors = 0;
        inputMethod.value = "voice";

        let finalChunk = "";
        let interimChunk = "";

        const startIdx = Math.max(event.resultIndex, nextResultIndex);
        for (let i = startIdx; i < event.results.length; i++) {
            const transcript = event.results[i][0].transcript;
            if (event.results[i].isFinal) {
                finalChunk += (finalChunk ? " " : "") + transcript.trim();
                nextResultIndex = i + 1;
            } else {
                interimChunk += (interimChunk ? " " : "") + transcript.trim();
            }
        }

        if (finalChunk) {
            if (interimFlushTimer) {
                clearTimeout(interimFlushTimer);
                interimFlushTimer = null;
            }
            unsubmittedInterim = "";
            committedText = committedText ? committedText + " " + finalChunk : finalChunk;
            commandInput.value = committedText;

            if (isAutoProceedEnabled()) {
                if (voiceStatus) {
                    voiceStatus.textContent = 'Voice captured: "' + committedText + '" — Processing...';
                }
                if (isSubmitting) {
                    pendingAutoSubmit = true;
                } else {
                    submitCommand(committedText, "voice");
                }
                return;
            }

            if (voiceStatus) {
                voiceStatus.textContent = "Voice captured: " + committedText;
            }
        } else if (interimChunk) {
            unsubmittedInterim = interimChunk;
            commandInput.value = committedText ? committedText + " " + interimChunk : interimChunk;
            if (voiceStatus) {
                voiceStatus.textContent = "Listening: " + interimChunk;
            }
            if (interimFlushTimer) {
                clearTimeout(interimFlushTimer);
            }
            if (isAutoProceedEnabled()) {
                interimFlushTimer = setTimeout(function () {
                    if (isRecognizing && !isSpeaking && unsubmittedInterim && isAutoProceedEnabled()) {
                        try {
                            recognition.stop();
                        } catch (err) {
                            // Ignore stop error
                        }
                    }
                }, 1900);
            }
        }
    };

    recognition.onerror = function (event) {
        if (event.error === "no-speech" || event.error === "aborted") {
            return;
        }

        if (
            event.error === "not-allowed" ||
            event.error === "service-not-allowed" ||
            event.error === "audio-capture"
        ) {
            pendingMode = null;
            micMode = "idle";
            isRecognizing = false;
            updateMicUI();
            if (voiceStatus) {
                voiceStatus.textContent = "Microphone access error (" + event.error + "). Please check browser permissions.";
            }
            return;
        }

        consecutiveErrors += 1;
        if (voiceStatus) {
            voiceStatus.textContent = "Voice notice: " + event.error;
        }
        if (consecutiveErrors >= 3) {
            stopVoice("Microphone stopped after repeated errors.");
        }
    };

    recognition.onend = function () {
        isRecognizing = false;
        if (interimFlushTimer) {
            clearTimeout(interimFlushTimer);
            interimFlushTimer = null;
        }

        if (pausedForTts) {
            updateMicUI();
            return;
        }

        if (unsubmittedInterim && isAutoProceedEnabled() && !isSubmitting) {
            const pendingSpeech = commandInput.value.trim();
            unsubmittedInterim = "";
            if (pendingSpeech) {
                submitCommand(pendingSpeech, "voice");
            }
        }

        if (pendingMode) {
            const nextMode = pendingMode;
            pendingMode = null;
            startMode(nextMode);
            return;
        }

        if (micMode === "live") {
            restartTimer = setTimeout(startRecognitionSafely, 150);
            return;
        }

        if (micMode === "single") {
            micMode = "idle";
            updateMicUI();
            if (voiceStatus && voiceStatus.textContent.startsWith("Listening")) {
                voiceStatus.textContent = "Speak finished.";
            }
        } else {
            updateMicUI();
        }
    };
});
