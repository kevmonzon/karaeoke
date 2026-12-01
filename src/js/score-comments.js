/*
 * score-comments.js — the words under the score. PURE (no DOM, no clock) → unit-tested.
 *
 * scoring.js scoreBand() still decides the band and its colour; this module only picks the
 * comment line, from four pools: English or Filipino (Taglish), each Family friendly (the
 * default) or Trash talk. Config: score.commentLang ("en" | "fil") and score.trashTalk.
 *
 * Tiers (Rae's rule: no score below 50 is ever shown, so 50 is the "floor" tier):
 *   jackpot (a fun 100) · excellent 96–100 · good 86–95 · ok 71–85 · meh 51–70 · floor ≤ 50
 *
 * Lines are dealt from a SHUFFLED DECK per pool and tier: no line comes back until every line of
 * its tier has been shown, and a fresh shuffle never starts with the line just shown.
 *
 * TRASH-TALK RULES, both languages (the deny-list test in test/score-comments.test.js enforces
 * the word-level ones):
 *   - Roast the singing, never the singer: nothing about looks, body, age, gender, family, money
 *     or where someone is from.
 *   - No swearing, slurs, personal insults or sexual content.
 *   - No self-harm or violence wording, not even as an idiom ("fire drill", not "cry for help").
 *   - Never name anyone: the singer's name already has its own line on the card.
 *   - The harshest line still sits at "teasing a friend", never "humiliating a guest".
 *
 * The lines were reviewed by Rae in ~/code/2026-12-01-karaeoke-score-comments-review.csv (outside
 * the repo). Each Filipino line carries its English meaning as a comment, so anyone editing a pool
 * can check what it says. Pools are plain string arrays: edit freely, keep at least 5 lines per
 * tier and 3 per jackpot (the tests check).
 */

import { mulberry32, newSeed } from "./fun-score.js";

/** Every tier, highest first; "jackpot" only ever comes from a fun score. */
export const COMMENT_TIERS = Object.freeze(["jackpot", "excellent", "good", "ok", "meh", "floor"]);
export const COMMENT_LANGS = Object.freeze(["en", "fil"]);
export const COMMENT_TONES = Object.freeze(["family", "trash"]);

function deepFreeze(o) {
  for (const k of Object.keys(o)) if (o[k] && typeof o[k] === "object") deepFreeze(o[k]);
  return Object.freeze(o);
}

export const COMMENTS = deepFreeze({
  en: {
    family: {
      excellent: [
        "Excellent singing!",
        "Superstar!",
        "Encore! Encore!",
        "Born to sing!",
        "The room is cheering for you!",
        "That gave everyone goosebumps!",
        "Bring out the trophy!",
        "Pure magic!",
      ],
      good: [
        "Good job!",
        "Great voice!",
        "That was lovely!",
        "Beautiful singing!",
        "What a performance!",
        "You nailed it!",
        "The crowd loved that!",
        "Sing us another one!",
      ],
      ok: [
        "Not bad!",
        "Nice try, keep going!",
        "Getting there!",
        "Solid effort!",
        "That had heart!",
        "Nice one, keep it up!",
        "A few more songs and you're a pro!",
        "Good energy!",
      ],
      meh: [
        "You need more effort",
        "Practice makes perfect!",
        "Warm-up round, right?",
        "Every star starts somewhere!",
        "Try another song, you've got this!",
        "Thanks for singing!",
        "The next one's yours!",
        "Brave choice of song!",
      ],
      floor: [
        "Every song counts. Next one!",
        "Warm-up done. Now the real one!",
        "Keep singing, star!",
        "Singing is for everyone!",
        "Points for courage!",
        "The mic is proud of you!",
        "Shake it off and sing again!",
        "Fun first, scores later!",
      ],
      jackpot: [
        "JACKPOT! A perfect 100!",
        "A perfect 100!",
        "100! Legend!",
        "Perfect score! Take a bow!",
        "JACKPOT! Everyone, stand up!",
      ],
    },
    trash: {
      excellent: [
        "Fine. You can sing. Happy now?",
        "Who paid the machine?",
        "Okay, show-off.",
        "Save some talent for the rest of us.",
        "Annoyingly good.",
        "Ugh. Perfect. Typical.",
        "Nobody wants to sing after that. Thanks.",
        "Did you bring your own backing track?",
      ],
      good: [
        "Decent. Don't let it go to your head.",
        "Almost talented.",
        "Not terrible. Shocking.",
        "Close, but no cigar.",
        "Respectable. Barely.",
        "The machine is mildly impressed.",
        "You peaked in the chorus.",
        "Good. Don't quit your day job.",
      ],
      ok: [
        "Bold choices. Wrong ones.",
        "My ears are confused.",
        "The neighbours have questions.",
        "That was a choice.",
        "Your confidence is beautiful. Your pitch, less so.",
        "Somewhere, a music teacher sighed.",
        "Close enough for videoke.",
        "The melody called. It wants an apology.",
      ],
      meh: [
        "Was that singing or a fire drill?",
        "The dog left the room.",
        "Pass the mic. Please.",
        "The song would like a word with you.",
        "Even the backing track is embarrassed.",
        "Brave. Very, very brave.",
        "We'll call that a rehearsal.",
        "The lyrics were on screen, you know.",
      ],
      floor: [
        "50. The machine's pity points.",
        "The lowest score allowed. Congratulations.",
        "50: participation trophy.",
        "The machine is legally required to give you 50.",
        "50. It couldn't go lower.",
        "Rock bottom has a nice view.",
        "Somewhere below 50, your real score is hiding.",
        "50 points for showing up.",
      ],
      jackpot: [
        "100?! The machine is clearly broken.",
        "Rigged. Totally rigged.",
        "100. Someone call the referee.",
        "Who bribed the machine this time?",
        "100? Run it back. That can't be right.",
      ],
    },
  },
  fil: {
    family: {
      excellent: [
        "Ang galing-galing mo!",  // You're so, so good!
        "Bongga! Pang-concert!",  // Fabulous! Concert-worthy!
        "Idol!",  // Idol!
        "Pang-grand finals 'yan!",  // That's grand-finals level!
        "Grabe, ang ganda!",  // Wow, so beautiful!
        "Palakpakan! Standing ovation!",  // Applause! Standing ovation!
        "Ikaw na!",  // You're the one! (you win)
        "Ulitin mo, please!",  // Do it again, please!
      ],
      good: [
        "Galing! Ang ganda ng boses mo!",  // Great! Your voice is beautiful!
        "Ayos 'yan!",  // That's good!
        "Palakpakan natin 'yan!",  // Let's applaud that!
        "Ang sarap pakinggan!",  // So nice to listen to!
        "Pwede ka nang mag-concert!",  // You could do a concert already!
        "Galing mo, ha!",  // You're good, huh!
        "Isa pa! Isa pa!",  // One more! One more!
        "Nakaka-proud ka!",  // You make us proud!
      ],
      ok: [
        "Pwede na!",  // Good enough!
        "Kaya mo pa 'yan!",  // You can do even better!
        "Malapit na!",  // Almost there!
        "Ayos lang, tuloy lang!",  // It's fine, keep going!
        "May puso 'yung kanta mo!",  // Your singing had heart!
        "Konting practice pa, idol na!",  // A little more practice and you're an idol!
        "Okay 'yan, ganda ng energy!",  // That's okay, great energy!
        "Sige, isa pang kanta!",  // Go on, one more song!
      ],
      meh: [
        "Laban lang!",  // Keep fighting!
        "Practice pa tayo!",  // Let's practice more!
        "Warm-up pa lang 'yan, 'di ba?",  // That was just the warm-up, right?
        "Salamat sa pagkanta!",  // Thanks for singing!
        "Next song, babawi ka!",  // Next song, you'll make up for it!
        "Okay lang 'yan, enjoy lang!",  // It's okay, just enjoy!
        "Kanta lang, walang basagan!",  // Just sing, no judging!
        "Ang tapang ng song choice!",  // Brave song choice!
      ],
      floor: [
        "Okay lang 'yan, next song na!",  // It's okay, on to the next song!
        "Simula pa lang 'yan!",  // That's only the beginning!
        "Kanta lang nang kanta!",  // Just keep singing!
        "Ang mahalaga, nag-enjoy ka!",  // What matters is you enjoyed it!
        "Puntos para sa lakas ng loob!",  // Points for courage!
        "Bawi tayo sa susunod!",  // We'll make up for it next time!
        "Basta masaya, panalo!",  // As long as it's fun, it's a win!
        "Proud pa rin kami sa'yo!",  // We're still proud of you!
      ],
      jackpot: [
        "JACKPOT! Perfect 100, besh!",  // JACKPOT! Perfect 100, friend!
        "Ang lupet! 100!",  // Awesome! 100!
        "Perpekto! Sandaan!",  // Perfect! One hundred!
        "Tumayo ang lahat! 100!",  // Everyone on their feet! 100!
        "Ikaw na talaga! JACKPOT!",  // You really are the one! JACKPOT!
      ],
    },
    trash: {
      excellent: [
        "Sige na, magaling ka na. Masaya ka na?",  // Fine, you're good. Happy now?
        "Sino'ng nagbayad sa makina?",  // Who paid the machine?
        "Ang yabang!",  // What a show-off!
        "Tirhan mo naman kami ng talent.",  // Leave some talent for the rest of us.
        "Nakakainis, ang galing.",  // Annoyingly good.
        "Sino pa'ng kakanta pagkatapos niyan?",  // Who's going to sing after that?
        "Okay, ikaw na. Ikaw na lahat.",  // Okay, you win. You win everything.
        "May dala ka bang sariling minus one?",  // Did you bring your own backing track?
      ],
      good: [
        "Okay na 'yan. 'Wag lang lumaki ang ulo.",  // That's good. Just don't get a big head.
        "Muntik nang maging talented.",  // Almost talented.
        "Hindi masama. Nakakagulat.",  // Not bad. Surprising.
        "Pasado. Pero 'wag magyabang.",  // A pass. But don't brag.
        "Medyo impressed ang makina.",  // The machine is a bit impressed.
        "Sa chorus ka lang talaga bumawi.",  // Only the chorus saved you.
        "'Wag mo munang i-quit ang trabaho mo.",  // Don't quit your day job yet.
        "Muntik na, pero hindi pa rin.",  // Almost, but still no.
      ],
      ok: [
        "Sintunado pero confident!",  // Out of tune but confident!
        "Nalito ang tenga ko.",  // My ears got confused.
        "May tanong ang mga kapitbahay.",  // The neighbours have a question.
        "Iba 'yung tono mo, iba 'yung kanta.",  // Your key went one way, the song another.
        "Ang ganda ng confidence. 'Yung tono, hindi masyado.",  // The confidence is beautiful. The pitch, not so much.
        "Pwede na sa videoke.",  // Good enough for videoke.
        "Hinahanap ng kanta ang tono mo.",  // The song is looking for your pitch.
        "Napabuntong-hininga ang music teacher mo.",  // Your music teacher sighed.
      ],
      meh: [
        "Pang-banyo lang 'yan, besh.",  // That's shower-only singing, friend.
        "Umalis na 'yung aso.",  // The dog left.
        "Ipasa mo na ang mic. Please.",  // Pass the mic already. Please.
        "Kawawang kanta.",  // Poor song.
        "Nahiya pati ang minus one.",  // Even the backing track got embarrassed.
        "Ang tapang mo. Sobrang tapang.",  // You're brave. Very brave.
        "Rehearsal lang 'yan, 'di ba?",  // That was just rehearsal, right?
        "May lyrics naman sa screen, ha.",  // The lyrics are on screen, you know.
      ],
      floor: [
        "50. Awa na lang ng makina 'yan.",  // 50. That's just the machine's pity.
        "Pinakamababa na 'yan. Congrats, besh.",  // That's the lowest. Congrats, friend.
        "Pang-participation award.",  // Participation-award level.
        "Bawal daw kasi bumaba sa 50.",  // Apparently it's not allowed to go below 50.
        "50 para sa pagsipot.",  // 50 for showing up.
        "Kung pwede lang mas mababa…",  // If only it could go lower…
        "Sa ilalim ng 50, nagtatago ang totoong score mo.",  // Below 50, your real score is hiding.
        "Ang ganda ng view sa pinakailalim.",  // Nice view from the very bottom.
      ],
      jackpot: [
        "100?! Sira na yata ang makina.",  // 100?! The machine must be broken.
        "Luto 'to! Luto!",  // Rigged! It's rigged!
        "100? Tawagin ang referee!",  // 100? Call the referee!
        "Sino'ng nanuhol sa makina?",  // Who bribed the machine?
        "Ulitin! Hindi 'to totoo!",  // Again! This can't be real!
      ],
    },
  },
});

const own = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

/** score.trashTalk → the tone: exactly `true` is "trash"; anything else is "family". */
export function toneOf(setting) {
  return setting === true ? "trash" : "family";
}

/** score.commentLang → the language: "fil" or "en"; anything unknown is "en". */
export function langOf(setting) {
  return setting === "fil" ? "fil" : "en";
}

/**
 * The comment tier for a shown score. A jackpot wins over the number. A score that is not a
 * number reads as the floor tier (the lowest score shown is 50 anyway).
 */
export function tierFor(score, { jackpot = false } = {}) {
  if (jackpot === true) return "jackpot";
  const s = Math.round(Number(score));
  if (!Number.isFinite(s)) return "floor";
  if (s >= 96) return "excellent";
  if (s >= 86) return "good";
  if (s >= 71) return "ok";
  if (s >= 51) return "meh";
  return "floor";
}

/**
 * A dealer of comment lines: one shuffled deck per pool (language × tone) and tier.
 * `rng` defaults to a mulberry32 seeded from crypto; tests inject a seeded one.
 * next(lang, tone, tier) cleans its arguments (an unknown language → "en", tone → "family",
 * tier → "ok"), so a bad value can never leave the card blank.
 */
export function createCommentDeck({ rng } = {}) {
  const random = typeof rng === "function" ? rng : mulberry32(newSeed());
  const pick = (n) => {
    const x = random();
    return Math.min(n - 1, Math.max(0, Math.floor((Number.isFinite(x) ? x : 0) * n)));
  };
  const decks = new Map();   // "lang/tone/tier" → { order, pos, last }

  function shuffle(n, last) {
    const order = Array.from({ length: n }, (_, i) => i);
    for (let i = n - 1; i > 0; i--) {
      const j = pick(i + 1);
      const tmp = order[i]; order[i] = order[j]; order[j] = tmp;
    }
    if (n > 1 && order[0] === last) {
      const j = 1 + pick(n - 1);
      const tmp = order[0]; order[0] = order[j]; order[j] = tmp;
    }
    return order;
  }

  return {
    next(lang, tone, tier) {
      const l = own(COMMENTS, lang) ? lang : "en";
      const t = tone === "trash" ? "trash" : "family";
      const k = typeof tier === "string" && own(COMMENTS[l][t], tier) ? tier : "ok";
      const lines = COMMENTS[l][t][k];
      if (!lines.length) return "";
      const key = `${l}/${t}/${k}`;
      let d = decks.get(key);
      if (!d) { d = { order: shuffle(lines.length, -1), pos: 0, last: -1 }; decks.set(key, d); }
      if (d.pos >= d.order.length) { d.order = shuffle(lines.length, d.last); d.pos = 0; }
      const i = d.order[d.pos++];
      d.last = i;
      return lines[i];
    },
  };
}
