// Runtime language layer for JEW HRMS: English (default, untouched) / हिंदी / Hinglish.
// It translates the TEXT THE USER SEES (text nodes + placeholder/title/aria-label/alt) from a dictionary, so every
// screen is covered without touching each component, and anything not in the dictionary simply stays English.
// Switching back to English restores the original text exactly. Elements with data-no-tr are never touched.
import { DICT_1 } from "./i18n-dict-1";
import { DICT_2 } from "./i18n-dict-2";
import { DICT_3 } from "./i18n-dict-3";
import { DICT_4 } from "./i18n-dict-4";
import { DICT_5 } from "./i18n-dict-5";
import { DICT_6 } from "./i18n-dict-6";

export type Lang = "en" | "hi" | "hing";
const STORE_KEY = "jew-lang";
const ALL: Array<[string, string, string]> = [...DICT_1, ...DICT_2, ...DICT_3, ...DICT_4, ...DICT_5, ...DICT_6];
const clean = (s: string) => s.replace(/&amp;/g, "&").replace(/\s+/g, " ").trim();

const HI = new Map<string, string>(), HING = new Map<string, string>(), HI_L = new Map<string, string>(), HING_L = new Map<string, string>();
for (const [en, hi, hing] of ALL) {
  const k = clean(en);
  if (!HI.has(k)) { HI.set(k, hi); HING.set(k, hing); }
  const kl = k.toLowerCase();
  // short words (in / out / IN / May ...) are matched case-sensitively only
  if (k.length > 4 && !HI_L.has(kl)) { HI_L.set(kl, hi); HING_L.set(kl, hing); }
}

const MONTHS: Record<string, [string, string]> = {
  january: ["जनवरी", "January"], february: ["फ़रवरी", "February"], march: ["मार्च", "March"], april: ["अप्रैल", "April"], may: ["मई", "May"], june: ["जून", "June"],
  july: ["जुलाई", "July"], august: ["अगस्त", "August"], september: ["सितंबर", "September"], october: ["अक्टूबर", "October"], november: ["नवंबर", "November"], december: ["दिसंबर", "December"],
  jan: ["जन", "Jan"], feb: ["फ़र", "Feb"], mar: ["मार्च", "Mar"], apr: ["अप्रै", "Apr"], jun: ["जून", "Jun"], jul: ["जुला", "Jul"], aug: ["अग", "Aug"], sep: ["सित", "Sep"], sept: ["सित", "Sept"], oct: ["अक्टू", "Oct"], nov: ["नव", "Nov"], dec: ["दिस", "Dec"],
};
const DAYS: Record<string, [string, string]> = {
  sunday: ["रविवार", "Sunday"], monday: ["सोमवार", "Monday"], tuesday: ["मंगलवार", "Tuesday"], wednesday: ["बुधवार", "Wednesday"], thursday: ["गुरुवार", "Thursday"], friday: ["शुक्रवार", "Friday"], saturday: ["शनिवार", "Saturday"],
  sun: ["रवि", "Sun"], mon: ["सोम", "Mon"], tue: ["मंगल", "Tue"], wed: ["बुध", "Wed"], thu: ["गुरु", "Thu"], fri: ["शुक्र", "Fri"], sat: ["शनि", "Sat"],
};
const DATE_WORDS = new RegExp("^(?:(?:" + Object.keys(DAYS).join("|") + ")\\.?,? )?(?:\\d{1,2} )?(?:" + Object.keys(MONTHS).join("|") + ")\\.?,?(?: \\d{1,2})?(?:,? \\d{4})?$", "i");

type Pat = { re: RegExp; hi: (m: RegExpMatchArray) => string; hing: (m: RegExpMatchArray) => string };
// attendance issue / status words inside server notifications: [हिंदी, Hinglish]
const ISSUE: Record<string, [string, string]> = {
  "Late Arrival": ["देर से पहुँचना", "Late Arrival"], "Short Hours": ["कम घंटे", "Short Hours"], "Early Going": ["जल्दी जाना", "Early Going"],
  "Late Coming": ["देर से आना", "Late Coming"], "Missing Mark Out": ["मार्क आउट नहीं", "Missing Mark Out"], "Missing Mark In": ["मार्क इन नहीं", "Missing Mark In"],
  "Late Coming Check-in": ["देर से चेक-इन", "Late Coming Check-in"],
};
const STATE: Record<string, [string, string]> = {
  "Approved as Present": ["उपस्थित के रूप में मंज़ूर", "Present maan ke approve"], "Rejected": ["अस्वीकार", "Reject"], "Approved": ["मंज़ूर", "Approve"],
  "Approved as Check-Out": ["चेक-आउट के रूप में मंज़ूर", "Check-Out maan ke approve"], "Checked In": ["चेक-इन माना गया", "Check-In maana gaya"],
  "Marked Half Day": ["हाफ़ डे लगा", "Half Day laga"], "Marked Late Coming": ["देर से आना दर्ज", "Late Coming mark hua"],
};
const iw = (w: string, l: 0 | 1) => (ISSUE[w] ? ISSUE[w][l] : w);
const sw = (w: string, l: 0 | 1) => (STATE[w] ? STATE[w][l] : w);
const ISS = "(Late Arrival|Short Hours|Early Going|Late Coming Check-in|Late Coming|Missing Mark Out|Missing Mark In)";
// day decision on Leave / Late-Early / On Duty requests (10 Dec 2026)
const DAYD = "(Present|Half Day|Absent|Late Coming|Early Going)";
const DAYD_HI: Record<string, string> = { "Present": "उपस्थित", "Half Day": "हाफ़ डे", "Absent": "अनुपस्थित", "Late Coming": "देर से आना", "Early Going": "जल्दी जाना" };
const WHO: Record<string, [string, string]> = { "Department Head": ["डिपार्टमेंट हेड", "Dept Head"], "HR": ["HR", "HR"], "approver": ["अप्रूवर", "Approver"] };
const dd = (w: string, l: 0 | 1) => (l === 0 ? DAYD_HI[w] || w : w);
const who = (w: string, l: 0 | 1) => (WHO[w] ? WHO[w][l] : w);

const PATTERNS: Pat[] = [
  // 12 Dec 2026: attendance screen card (Geofence / Range / You)
  { re: /^(\d+) m from site$/, hi: (m) => `साइट से ${m[1]} मीटर`, hing: (m) => `site se ${m[1]} m` },
  { re: /^Outside, move (\d+) m closer$/, hi: (m) => `बाहर — ${m[1]} मीटर और पास आएँ`, hing: (m) => `Bahar — ${m[1]} m aur paas aayein` },
  // 15 Dec 2026: Locations screen (Dept Head radius limit, remove-location confirm box)
  { re: /^Department Heads can set a radius of at most (\d+) m\. Ask HR for a bigger radius\.$/, hi: (m) => `डिपार्टमेंट हेड अधिकतम ${m[1]} मीटर दायरा रख सकते हैं। इससे बड़ा दायरा चाहिए तो HR से कहें।`, hing: (m) => `Dept Head max ${m[1]} m radius rakh sakte hain. Isse bada radius chahiye to HR se kahein.` },
  { re: /^Remove location "(.+)"(?: from (.+))?\? They will not be able to punch at this location any more\.$/, hi: (m) => `${m[2] ? m[2] + " से " : ""}"${m[1]}" लोकेशन हटाएँ? इसके बाद इस लोकेशन पर हाज़िरी नहीं लगेगी।`, hing: (m) => `${m[2] ? m[2] + " se " : ""}"${m[1]}" location hatayein? Iske baad is location par attendance nahi lagegi.` },
  { re: /^Your phone date \/ time is wrong by (\d+) minutes\. .*$/, hi: (m) => `आपके फ़ोन की तारीख / समय ${m[1]} मिनट गलत है। फ़ोन की Settings में 'Automatic date & time' चालू करें, फिर हाज़िरी लगाएँ।`, hing: (m) => `Aapke phone ki date / time ${m[1]} min galat hai. Phone Settings me 'Automatic date & time' ON karein, phir attendance lagayein.` },
  { re: /^Fake \/ mock GPS location found \((.+)\)\. .*$/, hi: (m) => `नकली (मॉक) GPS लोकेशन मिली (${m[1]})। कोई भी फ़ेक-लोकेशन ऐप बंद करें, फ़ोन के Developer options में 'Mock location app' हटाएँ, लोकेशन चालू रखें, फिर हाज़िरी लगाएँ।`, hing: (m) => `Fake (mock) GPS location mili (${m[1]}). Koi bhi fake-location app band karein, phone ke Developer options me 'Mock location app' hatayein, Location ON rakhein, phir attendance lagayein.` },
  { re: /^This phone is already used for attendance by (.+)\. One phone can mark attendance for only one employee\. .*$/, hi: (m) => `यह फ़ोन पहले से ${m[1]} की हाज़िरी के लिए इस्तेमाल हो रहा है। एक फ़ोन से सिर्फ़ एक कर्मचारी की हाज़िरी लग सकती है। अपना फ़ोन इस्तेमाल करें या HR से संपर्क करें।`, hing: (m) => `Ye phone pehle se ${m[1]} ki attendance ke liye use ho raha hai. Ek phone se sirf ek employee ki attendance lag sakti hai. Apna phone use karein ya HR se contact karein.` },
  { re: /^(.+) tried Mark (In|Out) at (\S+) with a fake GPS location\. The punch was refused\.$/, hi: (m) => `${m[1]} ने ${m[3]} बजे नकली GPS लोकेशन से मार्क ${m[2] === "In" ? "इन" : "आउट"} करने की कोशिश की। हाज़िरी नहीं लगने दी गई।`, hing: (m) => `${m[1]} ne ${m[3]} baje fake GPS location se Mark ${m[2]} karne ki koshish ki. Punch block kar diya gaya.` },
  { re: /^(.+) tried Mark (In|Out) at (\S+) on a phone already used by (.+)\. The punch was refused\.$/, hi: (m) => `${m[1]} ने ${m[3]} बजे ऐसे फ़ोन से मार्क ${m[2] === "In" ? "इन" : "आउट"} करने की कोशिश की जो ${m[4]} इस्तेमाल करते हैं। हाज़िरी नहीं लगने दी गई।`, hing: (m) => `${m[1]} ne ${m[3]} baje ${m[4]} ke phone se Mark ${m[2]} karne ki koshish ki. Punch block kar diya gaya.` },
  { re: new RegExp("^" + ISS + " needs HR review\\.$"), hi: (m) => `${iw(m[1], 0)} — HR की जाँच बाकी है।`, hing: (m) => `${m[1]} — HR review baaki hai.` },
  { re: new RegExp("^" + ISS + ": (Approved as Present|Rejected|Approved as Check-Out|Checked In|Marked Half Day|Marked Late Coming|Approved)$"), hi: (m) => `${iw(m[1], 0)}: ${sw(m[2], 0)}`, hing: (m) => `${m[1]}: ${sw(m[2], 1)}` },
  { re: /^(.+) leave is pending approval\.$/, hi: (m) => `${m[1]} — मंज़ूरी बाकी है।`, hing: (m) => `${m[1]} — approval baaki hai.` },
  { re: /^(Late Coming|Early Going) on (\S+) pending your Department Head's review\.$/, hi: (m) => `${iw(m[1], 0)} (${m[2]}) — आपके डिपार्टमेंट हेड की जाँच बाकी है।`, hing: (m) => `${m[1]} (${m[2]}) — aapke Dept Head ka review baaki hai.` },
  { re: /^(Late Coming|Early Going) on (\S+): approved by Department Head, pending HR\.$/, hi: (m) => `${iw(m[1], 0)} (${m[2]}): डिपार्टमेंट हेड ने मंज़ूर किया, HR की मंज़ूरी बाकी।`, hing: (m) => `${m[1]} (${m[2]}): Dept Head ne approve kiya, HR approval baaki.` },
  { re: /^(Late Coming|Early Going) on (\S+): (Approved|Rejected)$/, hi: (m) => `${iw(m[1], 0)} (${m[2]}): ${sw(m[3], 0)}`, hing: (m) => `${m[1]} (${m[2]}): ${sw(m[3], 1)}` },
  { re: /^On Duty from (\S+) to (\S+) pending (Department Head|approver) review\.$/, hi: (m) => `ऑन ड्यूटी ${m[1]} से ${m[2]} — ${m[3] === "approver" ? "अप्रूवर" : "डिपार्टमेंट हेड"} की जाँच बाकी है।`, hing: (m) => `On Duty ${m[1]} se ${m[2]} — ${m[3] === "approver" ? "approver" : "Dept Head"} ka review baaki hai.` },
  { re: /^On Duty (\S+) to (\S+): Department Head approved; pending final approval\.$/, hi: (m) => `ऑन ड्यूटी ${m[1]} से ${m[2]}: डिपार्टमेंट हेड ने मंज़ूर किया, अंतिम मंज़ूरी बाकी।`, hing: (m) => `On Duty ${m[1]} se ${m[2]}: Dept Head ne approve kiya, final approval baaki.` },
  { re: /^On Duty (\S+) to (\S+): (Approved|Rejected)$/, hi: (m) => `ऑन ड्यूटी ${m[1]} से ${m[2]}: ${sw(m[3], 0)}`, hing: (m) => `On Duty ${m[1]} se ${m[2]}: ${sw(m[3], 1)}` },
  { re: /^(.+) applied for (.+) \((.+)\) — pending your (HR|MD|Department Head) approval\.$/, hi: (m) => `${m[1]} ने ${m[2]} (${m[3]}) के लिए आवेदन किया — आपकी (${m[4]}) मंज़ूरी बाकी है।`, hing: (m) => `${m[1]} ne ${m[2]} (${m[3]}) apply ki — aapka (${m[4]}) approval baaki hai.` },
  { re: /^Leave approved by HR \(final\): (.+)$/, hi: (m) => `HR ने छुट्टी अंतिम रूप से मंज़ूर की: ${m[1]}`, hing: (m) => `HR ne leave final approve ki: ${m[1]}` },
  { re: /^Leave approved by MD: (.+)$/, hi: (m) => `MD ने छुट्टी मंज़ूर की: ${m[1]}`, hing: (m) => `MD ne leave approve ki: ${m[1]}` },
  { re: /^(\d+) days? left$/, hi: (m) => `${m[1]} दिन बाकी`, hing: (m) => `${m[1]} din baaki` },
  { re: /^Max (\d+) days at a time$/, hi: (m) => `एक बार में अधिकतम ${m[1]} दिन`, hing: (m) => `Ek baar me max ${m[1]} din` },
  { re: /^Balance: (.+) days? remaining\.$/, hi: (m) => `बैलेंस: ${m[1]} दिन बाकी।`, hing: (m) => `Balance: ${m[1]} din baaki.` },
  { re: /^(\d+(?:\.\d+)?) days?$/, hi: (m) => `${m[1]} दिन`, hing: (m) => `${m[1]} din` },
  { re: /^(\d+(?:\.\d+)?) hrs?$/, hi: (m) => `${m[1]} घंटे`, hing: (m) => `${m[1]} ghante` },
  { re: /^(\d+) min(?:s|utes)?$/, hi: (m) => `${m[1]} मिनट`, hing: (m) => `${m[1]} min` },
  { re: /^(\d+) m radius$/, hi: (m) => `${m[1]} मीटर दायरा`, hing: (m) => `${m[1]} m radius` },
  { re: /^Location not assigned\. Please contact your Dept Head \((.+)\)\.$/, hi: (m) => `लोकेशन असाइन नहीं है। कृपया अपने डिपार्टमेंट हेड (${m[1]}) से संपर्क करें।`, hing: (m) => `Location assign nahi hai. Please apne Dept Head (${m[1]}) se contact karein.` },
  { re: /^(\d+) pending$/i, hi: (m) => `${m[1]} लंबित`, hing: (m) => `${m[1]} pending` },
  { re: /^(\d+) On Duty$/, hi: (m) => `${m[1]} ऑन ड्यूटी`, hing: (m) => `${m[1]} On Duty` },
  // ---- warnings with names / dates / numbers (5 Dec 2026)
  { re: /^Outside assigned geofence\. Your GPS signal is weak \(about (\d+) m\)\. .*$/, hi: (m) => `तय दायरे (geofence) से बाहर। आपका GPS सिग्नल कमज़ोर है (लगभग ${m[1]} मीटर)। खुली जगह पर जाएँ, कुछ सेकंड रुकें और फिर से कोशिश करें।`, hing: (m) => `Geofence ke bahar. Aapka GPS signal kamzor hai (lagbhag ${m[1]} m). Khuli jagah par jaayein, kuch second rukein aur phir try karein.` },
  { re: /^Sent to (.+) for approval\. You can mark attendance once it is approved\.$/, hi: (m) => `${m[1]} को मंज़ूरी के लिए भेजा गया। मंज़ूरी के बाद आप हाज़िरी लगा सकेंगे।`, hing: (m) => `${m[1]} ko approval ke liye bheja gaya. Approve hone ke baad aap attendance laga sakenge.` },
  { re: /^Today's attendance was already resolved by HR \((.+)\)\.$/, hi: (m) => `आज की हाज़िरी HR पहले ही निपटा चुका है (${m[1]})।`, hing: (m) => `Aaj ki attendance HR pehle hi resolve kar chuka hai (${m[1]}).` },
  { re: /^This day is already marked (.+)\.$/, hi: (m) => `इस दिन पहले से ${m[1]} लगा है।`, hing: (m) => `Is din pehle se ${m[1]} laga hai.` },
  { re: /^Attendance could not be marked: (.+)$/, hi: (m) => `हाज़िरी नहीं लग पाई: ${m[1]}`, hing: (m) => `Attendance nahi lag payi: ${m[1]}` },
  { re: /^Marked (Present|Half Day|Absent)\.$/, hi: (m) => `${m[1] === "Present" ? "उपस्थित" : m[1] === "Absent" ? "अनुपस्थित" : "हाफ़ डे"} लगाया गया।`, hing: (m) => `${m[1]} laga diya.` },
  { re: /^Insufficient leave balance for (.+): (\S+) day\(s\) left after counting (\S+) day\(s\) you have already applied for and are waiting for approval\.$/, hi: (m) => `${m[1]} का बैलेंस कम है: मंज़ूरी के इंतज़ार वाले ${m[3]} दिन गिनने के बाद ${m[2]} दिन बचे हैं।`, hing: (m) => `${m[1]} ka balance kam hai: approval ke intezaar wale ${m[3]} din ginne ke baad ${m[2]} din bache hain.` },
  { re: /^Casual Leave is limited to (\S+) days per month\. You already have (\S+) day\(s\) of Casual Leave this month; this (\S+)-day request would exceed that\.$/, hi: (m) => `कैज़ुअल लीव महीने में ${m[1]} दिन तक ही है। इस महीने आपकी ${m[2]} दिन की कैज़ुअल लीव पहले से है; यह ${m[3]} दिन का आवेदन सीमा से ज़्यादा हो जाएगा।`, hing: (m) => `Casual Leave mahine me ${m[1]} din tak hi hai. Is mahine aapki ${m[2]} din ki Casual Leave pehle se hai; ye ${m[3]} din ki request limit se zyada ho jayegi.` },
  { re: /^Cancellation dates must be within the approved leave period \((\S+) to (\S+)\)\.$/, hi: (m) => `रद्द करने की तारीखें मंज़ूर छुट्टी (${m[1]} से ${m[2]}) के अंदर होनी चाहिए।`, hing: (m) => `Cancel ki dates approved leave (${m[1]} se ${m[2]}) ke andar honi chahiye.` },
  { re: /^Cancel dates must be within the leave \((\S+) to (\S+)\)\.$/, hi: (m) => `रद्द करने की तारीखें छुट्टी (${m[1]} से ${m[2]}) के अंदर होनी चाहिए।`, hing: (m) => `Cancel ki dates leave (${m[1]} se ${m[2]}) ke andar honi chahiye.` },
  { re: /^Leave cannot be back-dated more than (\d+) days\. Please contact HR\.$/, hi: (m) => `छुट्टी ${m[1]} दिन से ज़्यादा पीछे की तारीख की नहीं ली जा सकती। कृपया HR से संपर्क करें।`, hing: (m) => `Leave ${m[1]} din se zyada purani date ki nahi li ja sakti. Please HR se contact karein.` },
  { re: /^Approved by Department Head — pending (.+)\.$/, hi: (m) => `डिपार्टमेंट हेड ने मंज़ूर किया — ${m[1]} बाकी।`, hing: (m) => `Dept Head ne approve kiya — ${m[1]} baaki.` },
  { re: /^Already marked as (.+)\.$/, hi: (m) => `पहले से ${m[1]} लगा है।`, hing: (m) => `Pehle se ${m[1]} laga hai.` },
  { re: /^Could not mark as (.+)\. The employee may not have enough (.+) balance\.$/, hi: (m) => `${m[1]} नहीं लग पाई। शायद कर्मचारी के पास ${m[2]} का बैलेंस कम है।`, hing: (m) => `${m[1]} nahi lag payi. Shayad employee ke paas ${m[2]} ka balance kam hai.` },
  { re: /^Leave marked as (.+)\.$/, hi: (m) => `छुट्टी ${m[1]} के रूप में लगाई गई।`, hing: (m) => `Leave ${m[1]} ke roop me laga di.` },
  { re: /^You have already used (\d+) (.+) requests this month\.$/, hi: (m) => `इस महीने आप ${m[1]} ${m[2]} अनुरोध पहले ही कर चुके हैं।`, hing: (m) => `Is mahine aap ${m[1]} ${m[2]} requests pehle hi kar chuke hain.` },
  { re: /^You already have a (.+) application for this date\.$/, hi: (m) => `इस तारीख के लिए आपका ${m[1]} आवेदन पहले से है।`, hing: (m) => `Is date ke liye aapki ${m[1]} application pehle se hai.` },
  { re: /^Your (.+) application \((\S+) to (\S+)\) has been submitted\.$/, hi: (m) => `आपका ${m[1]} आवेदन (${m[2]} से ${m[3]}) जमा हो गया है।`, hing: (m) => `Aapki ${m[1]} application (${m[2]} se ${m[3]}) submit ho gayi hai.` },
  { re: /^Auto-cancelled: employee checked (in|out) on time at (\S+)\.$/, hi: (m) => `अपने आप रद्द: कर्मचारी ने ${m[2]} बजे समय पर चेक-${m[1] === "in" ? "इन" : "आउट"} किया।`, hing: (m) => `Apne aap cancel: employee ne ${m[2]} baje time par check-${m[1]} kiya.` },
  { re: /^You checked (in|out) on time at (\S+), so your (Late Coming|Early Going) request for (\S+) was cancelled automatically\.$/, hi: (m) => `आपने ${m[2]} बजे समय पर चेक-${m[1] === "in" ? "इन" : "आउट"} किया, इसलिए ${m[4]} का आपका ${iw(m[3], 0)} अनुरोध अपने आप रद्द हो गया।`, hing: (m) => `Aapne ${m[2]} baje time par check-${m[1]} kiya, isliye ${m[4]} ki aapki ${m[3]} request apne aap cancel ho gayi.` },
  { re: /^Auto-applied: (\d+)th late arrival this month \(more than (\d+) min after shift start\)\.$/, hi: (m) => `अपने आप लगा: इस महीने ${m[1]}वीं बार देर से पहुँचना (शिफ़्ट शुरू होने के ${m[2]} मिनट से ज़्यादा बाद)।`, hing: (m) => `Apne aap laga: is mahine ${m[1]}vi baar late arrival (shift start ke ${m[2]} min se zyada baad).` },
  { re: /^Your Sunday attendance for (\S+) was changed from Present to Absent: absent on 4 consecutive Sundays \(Sunday rule\)\.$/, hi: (m) => `${m[1]} की आपकी रविवार की हाज़िरी उपस्थित से अनुपस्थित की गई: लगातार 4 रविवार अनुपस्थित (रविवार नियम)।`, hing: (m) => `${m[1]} ki aapki Sunday attendance Present se Absent ki gayi: lagatar 4 Sunday absent (Sunday rule).` },
  { re: /^Half-day On Duty \((.+)\) \+ office for the other half: status changed from Half Day to Present\.$/, hi: (m) => `आधे दिन ऑन ड्यूटी (${m[1]}) + बाकी आधा दिन ऑफ़िस: स्थिति हाफ़ डे से उपस्थित की गई।`, hing: (m) => `Half-day On Duty (${m[1]}) + baaki aadha din office: status Half Day se Present kiya gaya.` },
  { re: /^Sent to (.+)\.$/, hi: (m) => `${m[1]} को भेजा गया।`, hing: (m) => `${m[1]} ko bheja gaya.` },
  // attendance ring under "In at" (9 Dec 2026; "yesterday" = shift duty, a night shift marked out next morning)
  { re: /^Marked In yesterday at (\d{1,2}:\d{2})$/, hi: (m) => `कल ${m[1]} बजे मार्क इन किया`, hing: (m) => `Kal ${m[1]} baje Mark In kiya` },
  { re: /^Marked In at (\d{1,2}:\d{2})$/, hi: (m) => `${m[1]} बजे मार्क इन किया`, hing: (m) => `${m[1]} baje Mark In kiya` },
  { re: /^(.+) \((\S+)\) tried to mark attendance from a new phone \((.+)\)\. Approve or reject it in Admin > Phone approvals\.$/, hi: (m) => `${m[1]} (${m[2]}) ने नए फ़ोन (${m[3]}) से हाज़िरी लगाने की कोशिश की। Admin > फ़ोन मंज़ूरी में मंज़ूर या अस्वीकार करें।`, hing: (m) => `${m[1]} (${m[2]}) ne naye phone (${m[3]}) se attendance lagane ki koshish ki. Admin > Phone approvals me approve ya reject karein.` },
  // anti-fraud Phase 1 (10 Dec 2026)
  { re: /^Mark Out is allowed only (\d+) minutes after Mark In \(you marked in at (\S+)\)\.$/, hi: (m) => `मार्क आउट, मार्क इन के ${m[1]} मिनट बाद ही लग सकता है (आपने ${m[2]} बजे मार्क इन किया)।`, hing: (m) => `Mark Out, Mark In ke ${m[1]} minute baad hi lag sakta hai (aapne ${m[2]} baje Mark In kiya).` },
  { re: /^This face is already registered for (.+)\. One person can have only one employee face\. Please contact HR\.$/, hi: (m) => `यह चेहरा पहले से ${m[1]} के नाम रजिस्टर है। एक व्यक्ति का चेहरा सिर्फ़ एक कर्मचारी पर रजिस्टर हो सकता है। कृपया HR से संपर्क करें।`, hing: (m) => `Ye chehra pehle se ${m[1]} ke naam register hai. Ek insaan ka chehra sirf ek employee par register ho sakta hai. Please HR se contact karein.` },
  // someone else's face - look-alike check (10 Dec 2026)
  { re: /^This face matches another employee \((.+)\)\. Every employee must mark attendance with their own face\. Please contact your Dept Head\.$/, hi: (m) => `यह चेहरा किसी दूसरे कर्मचारी (${m[1]}) से मिलता है। हर कर्मचारी को अपनी हाज़िरी अपने ही चेहरे से लगानी है। कृपया अपने डिपार्टमेंट हेड से संपर्क करें।`, hing: (m) => `Ye chehra kisi dusre employee (${m[1]}) se milta hai. Har employee ko apni attendance apne hi chehre se lagani hai. Please apne Dept Head se contact karein.` },
  { re: /^(.+) tried Mark (In|Out) at (\S+) with a face that matches (.+)\. The punch was (refused|allowed - please check it)\.$/, hi: (m) => `${m[1]} ने ${m[3]} बजे ऐसे चेहरे से मार्क ${m[2] === "In" ? "इन" : "आउट"} करने की कोशिश की जो ${m[4]} से मिलता है। ${m[5] === "refused" ? "हाज़िरी नहीं लगने दी गई।" : "हाज़िरी लग गई - कृपया जाँच करें।"}`, hing: (m) => `${m[1]} ne ${m[3]} baje aise chehre se Mark ${m[2]} karne ki koshish ki jo ${m[4]} se milta hai. ${m[5] === "refused" ? "Punch block kar diya gaya." : "Punch lag gaya - please check karein."}` },
  // Dept Head / HR marks the day of a Leave / Late-Early / On Duty request (10 Dec 2026)
  { re: new RegExp("^Marked " + DAYD + " by (Department Head|HR|approver)\\.(?: (.+))?$"), hi: (m) => `${who(m[2], 0)} ने ${dd(m[1], 0)} लगाया।${m[3] ? " " + m[3] : ""}`, hing: (m) => `${who(m[2], 1)} ne ${m[1]} lagaya.${m[3] ? " " + m[3] : ""}` },
  { re: new RegExp("^Sent to HR with your choice: " + DAYD + "\\.$"), hi: (m) => `आपकी पसंद (${dd(m[1], 0)}) के साथ HR को भेजा गया।`, hing: (m) => `Aapki choice (${m[1]}) ke saath HR ko bheja gaya.` },
  { re: new RegExp("^(Late Coming|Early Going) on (\\S+): Marked " + DAYD + " by (Department Head|HR|approver)\\.(?: (.+))?$"), hi: (m) => `${iw(m[1], 0)} (${m[2]}): ${who(m[4], 0)} ने ${dd(m[3], 0)} लगाया।${m[5] ? " " + m[5] : ""}`, hing: (m) => `${m[1]} (${m[2]}): ${who(m[4], 1)} ne ${m[3]} lagaya.${m[5] ? " " + m[5] : ""}` },
  { re: new RegExp("^On Duty (\\S+) to (\\S+): Marked " + DAYD + " by (Department Head|HR|approver)\\.(?: (.+))?$"), hi: (m) => `ऑन ड्यूटी ${m[1]} से ${m[2]}: ${who(m[4], 0)} ने ${dd(m[3], 0)} लगाया।${m[5] ? " " + m[5] : ""}`, hing: (m) => `On Duty ${m[1]} se ${m[2]}: ${who(m[4], 1)} ne ${m[3]} lagaya.${m[5] ? " " + m[5] : ""}` },
];

const lookup = (lang: Lang, key: string): string | null => {
  const exact = lang === "hi" ? HI : HING;
  const low = lang === "hi" ? HI_L : HING_L;
  return exact.get(key) ?? low.get(key.toLowerCase()) ?? null;
};

const translateCore = (lang: Lang, text: string): string | null => {
  const key = clean(text);
  if (!key || !/[A-Za-z]/.test(key)) return null;
  const hit = lookup(lang, key);
  if (hit != null) return hit;
  for (const p of PATTERNS) { const m = key.match(p.re); if (m) return lang === "hi" ? p.hi(m) : p.hing(m); }
  // "<phrase> (3)" countdowns, "<phrase>:" / "<phrase>," / "<phrase>." / "<phrase>…" with a trailing mark
  let m = key.match(/^(.*?) \((\d+)\)$/);
  if (m) { const b = lookup(lang, m[1]); if (b != null) return `${b} (${m[2]})`; }
  m = key.match(/^(.*?)([,:.…!?]+)$/);
  if (m) { const b = lookup(lang, m[1]); if (b != null) return b + m[2]; }
  // "In 09:30" style  /  "Status: Approved"  -> translate the label before a colon when the rest is not text we know
  m = key.match(/^([A-Za-z][A-Za-z \/&-]{1,40}): (.+)$/);
  if (m) { const b = lookup(lang, m[1] + ":") ?? lookup(lang, m[1]); const rest = translateCore(lang, m[2]); if (b != null) return `${b.replace(/[:：]$/, "")}: ${rest ?? m[2]}`; }
  // month / weekday words inside a date-looking string
  if (DATE_WORDS.test(key)) {
    const i = lang === "hi" ? 0 : 1;
    return key.replace(/[A-Za-z]+/g, (w) => { const l = w.toLowerCase(); const r = MONTHS[l] || DAYS[l]; return r ? r[i] : w; });
  }
  return null;
};

export const translateText = (lang: Lang, raw: string): string | null => {
  if (lang === "en") return null;
  const lead = raw.match(/^\s*/)![0], trail = raw.match(/\s*$/)![0];
  const out = translateCore(lang, raw);
  return out == null ? null : lead + out + trail;
};

// ------------------------------------------------------------------------------------------------ language state
let current: Lang = "en";
const listeners = new Set<(l: Lang) => void>();
try {
  const s = localStorage.getItem(STORE_KEY);
  if (s === "hi" || s === "hing" || s === "en") current = s;
  else if (/^hi\b/i.test(String((navigator.languages && navigator.languages[0]) || navigator.language || ""))) current = "hi";
} catch { /* storage blocked: stay English */ }
export const getLang = (): Lang => current;
export const subscribeLang = (fn: (l: Lang) => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; };

// ------------------------------------------------------------------------------------------------ DOM engine
const ATTRS = ["placeholder", "aria-label", "title", "alt"];
const textRec = new WeakMap<Text, { orig: string; out: string }>();
const attrRec = new WeakMap<Element, Record<string, { orig: string; out: string }>>();
const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "TEXTAREA", "NOSCRIPT", "CODE", "PRE"]);
const skipped = (el: Element | null): boolean => { for (let e = el; e; e = e.parentElement) { if (SKIP_TAGS.has(e.tagName) || e.hasAttribute("data-no-tr") || (e as HTMLElement).isContentEditable) return true; } return false; };

const doText = (node: Text) => {
  const cur = node.nodeValue ?? "";
  const rec = textRec.get(node);
  const orig = rec && cur === rec.out ? rec.orig : cur;
  if (current === "en") { if (rec && cur === rec.out) { node.nodeValue = rec.orig; } textRec.delete(node); return; }
  if (skipped(node.parentElement)) return;
  const t = translateText(current, orig);
  if (t == null) { textRec.delete(node); return; }
  if (t !== cur) { textRec.set(node, { orig, out: t }); node.nodeValue = t; } else if (!rec) textRec.set(node, { orig, out: t });
};
const doAttr = (el: Element, name: string) => {
  const cur = el.getAttribute(name);
  if (cur == null) return;
  const recs = attrRec.get(el) || {};
  const rec = recs[name];
  const orig = rec && cur === rec.out ? rec.orig : cur;
  if (current === "en") { if (rec && cur === rec.out) el.setAttribute(name, rec.orig); delete recs[name]; return; }
  if (skipped(el)) return;
  const t = translateText(current, orig);
  if (t == null) { delete recs[name]; return; }
  if (t !== cur) { recs[name] = { orig, out: t }; attrRec.set(el, recs); el.setAttribute(name, t); }
};
const walk = (root: Node) => {
  if (root.nodeType === Node.TEXT_NODE) { doText(root as Text); return; }
  if (root.nodeType !== Node.ELEMENT_NODE) return;
  const el = root as Element;
  for (const a of ATTRS) if (el.hasAttribute(a)) doAttr(el, a);
  const tw = document.createTreeWalker(el, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  let n: Node | null = tw.nextNode();
  while (n) {
    if (n.nodeType === Node.TEXT_NODE) doText(n as Text);
    else for (const a of ATTRS) if ((n as Element).hasAttribute(a)) doAttr(n as Element, a);
    n = tw.nextNode();
  }
};

let pending = new Set<Node>();
let scheduled = false;
const flush = () => {
  scheduled = false;
  const batch = pending; pending = new Set();
  batch.forEach((n) => { if (n.isConnected) walk(n); });
};
// setTimeout (not requestAnimationFrame): rAF is paused in background / hidden WebViews, which would leave new screens untranslated.
const schedule = (n: Node) => { pending.add(n); if (!scheduled) { scheduled = true; window.setTimeout(flush, 20); } };

let started = false;
export const initI18n = () => {
  if (started || typeof document === "undefined") return;
  started = true;
  document.documentElement.lang = current === "hi" ? "hi" : "en";
  const start = () => {
    const obs = new MutationObserver((records) => {
      for (const r of records) {
        if (r.type === "characterData") { if (r.target.nodeType === Node.TEXT_NODE) doText(r.target as Text); }
        else if (r.type === "attributes") { if (r.attributeName) doAttr(r.target as Element, r.attributeName); }
        else r.addedNodes.forEach((n) => schedule(n));
      }
    });
    obs.observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS });
    if (current !== "en") schedule(document.body);
  };
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start, { once: true });
};

export const setLang = (lang: Lang) => {
  if (lang === current) return;
  current = lang;
  try { localStorage.setItem(STORE_KEY, lang); } catch { /* ignore */ }
  document.documentElement.lang = lang === "hi" ? "hi" : "en";
  if (document.body) walk(document.body);
  listeners.forEach((fn) => fn(lang));
};
