// Personal Assistant spotlight: persona-toggled scripted replays (customer vs
// owner) mirroring docs/signalwire-demos/personal-assistant/agent.py. Data is
// fictional; tool names and gating are real.
(function () {
  // Scripted-tour dates stay relative so the replay never books "tomorrow"
  // in the past. isoDay(1) = tomorrow, isoDay(3) = the reschedule target.
  function isoDay(offset) {
    const d = new Date();
    d.setDate(d.getDate() + offset);
    return d.toISOString().slice(0, 10);
  }
  const TOMORROW = isoDay(1);
  const LATER = isoDay(3);

  const CUSTOMER = [
    { who: 'agent', text: "Thanks for calling Rivera Design Studio! This is Ethan. How can I help you today?" },
    { who: 'user', text: "I'd like to book an appointment for tomorrow afternoon." },
    { who: 'agent', text: "We offer thirty-minute consultations at fifty dollars. Want that one?",
      tool: { name: 'get_appointment_types', args: {},
              result: 'Consultation, 30 minutes, $50.' } },
    { who: 'user', text: "Yes, a consultation is fine." },
    { who: 'agent', text: "Tomorrow I have one, two thirty, and four o'clock open. Which works?",
      tool: { name: 'check_calendar_availability', args: { date: TOMORROW },
              result: 'Open slots: 1:00 pm, 2:30 pm, 4:00 pm.' } },
    { who: 'user', text: "Two thirty works." },
    { who: 'agent', text: "Can I get your name and number for the booking?" },
    { who: 'user', text: "Jamie Rivera, five five five, zero one four two." },
    { who: 'agent', text: "You're set for two thirty tomorrow, Jamie. Anything else?",
      tool: { name: 'book_appointment',
              args: { start_time: `${TOMORROW}T14:30:00`, appointment_type: 'Consultation',
                      attendee_name: 'Jamie Rivera', attendee_phone: '555-0142' },
              result: 'Google Calendar event created.' } },
    { who: 'user', text: "That's it, thanks!" },
  ];

  const OWNER = [
    { who: 'agent', text: "Hey, it's Ethan. Recognized your number. What do you need?" },
    { who: 'user', text: "Catch me up. Anything waiting?" },
    { who: 'agent', text: "Three unread emails and one new message from a customer.",
      tool: { name: 'check_unread_emails', args: {}, result: '3 unread emails.' } },
    { who: 'agent', text: "The message: Jamie Rivera asked to move this week's consultation.",
      tool: { name: 'get_messages', args: { status: 'unread' },
              result: '1 message: Jamie Rivera, reschedule request, normal urgency.' } },
    { who: 'user', text: "Move Jamie to later this week at ten." },
    { who: 'agent', text: "Done. The old slot is freed and ten o'clock later this week is booked.",
      tool: { name: 'update_appointment',
              args: { event_id: 'evt_84h2', new_time: `${LATER}T10:00:00` },
              result: 'Event updated on Google Calendar.' } },
    { who: 'user', text: "Read me the newest email." },
    { who: 'agent', text: "From the print shop: proofs are ready for pickup Monday.",
      tool: { name: 'read_email', args: { email_id: 'msg_1a9f' },
              result: 'Subject: Proofs ready. Body summarized aloud.' } },
    { who: 'user', text: "Great, that's all." },
    { who: 'agent', text: "I'll keep the rest warm until you call back." },
  ];

  window.SHOWCASE_DEMOS = window.SHOWCASE_DEMOS || {};
  window.SHOWCASE_DEMOS['assistant'] = {
    init(mount) {
      const stage = mount.querySelector('#assistant-replay');
      let player = new window.SpotlightPlayer(stage, CUSTOMER);
      const tabs = mount.querySelectorAll('.spot-tab[data-persona]');
      const onTab = (e) => {
        tabs.forEach((t) => t.classList.toggle('active', t === e.currentTarget));
        player.reset();
        player.destroy();
        player = new window.SpotlightPlayer(
          stage, e.currentTarget.dataset.persona === 'owner' ? OWNER : CUSTOMER);
      };
      tabs.forEach((t) => t.addEventListener('click', onTab));

      // Real click-to-call, alongside the scripted replay above: wired to
      // the shared assistant_live agent (experiences/assistant_live/agent.py)
      // exactly like web/concierge.js wires ShowcaseCall for its own demo.
      let call = null;
      const liveCall = mount.querySelector('#assistant-live-call');
      if (liveCall) {
        call = new window.ShowcaseCall({
          experience: 'assistant_live',
          videoContainer: liveCall.querySelector('#video-container'),
          connectBtn: liveCall.querySelector('#connect-btn'),
          disconnectBtn: liveCall.querySelector('#disconnect-btn'),
          statusEl: liveCall.querySelector('#status'),
          video: false,
          placeholderHtml: '',
          connectedText: 'Connected. Say hello.',
        });
      }

      return {
        destroy() {
          player.destroy();
          if (call) call.destroy();
        },
      };
    },
  };
})();
