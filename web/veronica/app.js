// Veronica spotlight tour: scripted replay of an email-correction call through
// the deterministic state machine. Turns and tool payloads mirror the real
// agent (docs/signalwire-demos/veronica/veronica.py); data is fictional.
(function () {
  const TURNS = [
    { who: 'agent', text: "Mars Investigations. We spoke before, Jamie. Last time we had trouble pinning down your email. Still talking to Jamie Rivera?" },
    { who: 'user', text: "Yeah, that's me." },
    { who: 'agent', text: "Good. I do my homework before I dial.",
      tool: { name: 'confirm_identity', args: { confirmed: true },
              result: 'Identity confirmed. Routing to email_confirm.', step: 'email_confirm' } },
    { who: 'agent', text: "I've got jrivera at gmial dot com in the file. That still good?" },
    { who: 'user', text: "No, that's wrong. It's jrivera at gmail dot com." },
    { who: 'agent', text: "Figured. Spell it out for me so I get it right this time.",
      tool: { name: 'process_email_confirmation', args: { confirmed: false },
              result: 'Candidate email cleared. Routing to email_collection.', step: 'email_collection' } },
    { who: 'user', text: "J R I V E R A, at, G M A I L, dot, C O M." },
    { who: 'agent', text: "Juliet Romeo India Victor Echo Romeo Alpha, at gmail dot com. That right?",
      tool: { name: 'submit_spelled_email', args: { email: 'jrivera@gmail.com', confirmed: false },
              result: 'Format check passed. Reading back in NATO phonetics.', step: 'email_collection' } },
    { who: 'user', text: "Yes, that's right." },
    { who: 'agent', text: "Checking it against the real world, not vibes.",
      tool: { name: 'submit_spelled_email', args: { email: 'jrivera@gmail.com', confirmed: true },
              result: 'Confirmed. Routing to zerobounce_check.', step: 'zerobounce_check' } },
    { who: 'agent', text: "Email checks out. Want me to send a confirmation there?",
      tool: { name: 'validate_email', args: { email: 'jrivera@gmail.com' },
              result: 'ZeroBounce: valid. Routing to email_send_consent.', step: 'email_send_consent' } },
    { who: 'user', text: "Sure, go ahead." },
    { who: 'agent', text: "Done. Check your inbox. Anything else before I close the file?",
      tool: { name: 'process_email_consent', args: { consented: true },
              result: 'Consent recorded. Postmark confirmation sent.', step: 'wrap_up' } },
    { who: 'user', text: "Nope, that covers it." },
    { who: 'agent', text: "Then the case is closed. Mars Investigations, signing off." },
  ];

  window.SHOWCASE_DEMOS = window.SHOWCASE_DEMOS || {};
  window.SHOWCASE_DEMOS['veronica'] = {
    init(mount) {
      const player = new window.SpotlightPlayer(mount.querySelector('#veronica-replay'), TURNS);

      // Real click-to-call, alongside the scripted replay above: wired to
      // the shared assistant_live agent (experiences/assistant_live/agent.py)
      // exactly like web/concierge.js wires ShowcaseCall for its own demo.
      let call = null;
      const liveCall = mount.querySelector('#veronica-live-call');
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
