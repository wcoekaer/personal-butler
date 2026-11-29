"use strict";
const $ = (id) => document.getElementById(id);
const uid = () => crypto.randomUUID();
let available = false;
let token = "",
  session = uid(),
  data,
  version = 0,
  reading = false,
  busy = false,
  lastUse = Date.now();
const signatures = new Map();
const stamp = (t) => new Date(t * 1000).toLocaleString();
function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}
function button(label, action) {
  const e = el("button", label);
  e.type = "button";
  e.onclick = action;
  return e;
}
function call(number, label) {
  if (data.site.drill) return el("p", label + " · practice number", "muted");
  const a = el("a", label + " · " + number, "call");
  a.href = "tel:" + number;
  return a;
}
function field(title, kind = "input", max = 600) {
  const label = el("label", title),
    input = el(kind);
  input.maxLength = max;
  input.autocomplete = "off";
  label.append(input);
  return [label, input];
}
function modal(title, ...children) {
  $("detail").replaceChildren(el("h2", title), ...children);
  if (!$("dialog").open) $("dialog").showModal();
}
function clearPerson() {
  version++;
  session = uid();
  data = null;
  signatures.clear();
  $("dialog").close();
  $("detail").replaceChildren();
  for (const id of [
    "directory",
    "receipts",
    "queue",
    "rolls",
    "notices",
    "school-incident",
    "publisher",
    "maintenance",
    "urgent",
  ])
    $(id).replaceChildren();
  $("work").hidden = true;
  $("status").textContent = "";
  if (window.speechSynthesis) speechSynthesis.cancel();
}
function signout() {
  clearPerson();
  available = false;
  token = "";
  $("login").hidden = false;
  $("link").value = "";
  $("institution").textContent = "Institution services";
  $("signout").hidden = true;
}
function endKiosk() {
  clearPerson();
  lastUse = Date.now();
  if (!document.hidden) refresh();
}
function connect(link) {
  try {
    const u = new URL(link);
    if (
      u.origin !== location.origin ||
      u.pathname !== "/campus/" ||
      !/^#[A-Za-z0-9_-]{32,100}\.[a-fA-F0-9]{64}$/.test(u.hash)
    )
      throw Error();
    signout();
    token = u.hash.slice(1).split(".")[0];
    refresh();
  } catch {
    $("status").textContent = "Use the institution link for this portal.";
  }
}
async function exchange(payload) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const resp = await fetch("/campus/api", {
      method: payload ? "POST" : "GET",
      cache: "no-store",
      signal: controller.signal,
      headers: {
        Authorization: "Bearer " + token,
        "X-Campus-Session": session,
        "X-School-Active": (data?.incidents || []).filter((b) => b.active).slice(0,64).map((b) => b.id).join(","),
        "X-Campus-On-Duty": available ? "1" : "0",
        "Content-Type": "application/json",
      },
      body: payload ? JSON.stringify(payload) : undefined,
    });
    if (!resp.ok) {
      if (resp.status === 401)
        throw Object.assign(
          Error("Access expired. Open a current institution link."),
          { expired: true },
        );
      const problem = await resp.text();
      let message = problem;
      try {
        message = JSON.parse(problem).error;
      } catch {}
      throw Error(message || "The institution could not confirm this action.");
    }
    return await resp.json();
  } finally {
    clearTimeout(timeout);
  }
}
async function refresh() {
  if (!token || reading || busy || document.hidden) return;
  reading = true;
  const v = version;
  try {
    const next = await exchange();
    if (v === version) render(next);
  } catch (e) {
    if (v === version) {
      if (e.expired) signout();
      else if (data) schoolPanel(false);
      $("status").textContent = e.expired
        ? e.message
        : "Offline · showing the last response. Use the listed phone contact for urgent help.";
    }
  } finally {
    reading = false;
  }
}
async function send(payload) {
  if (busy) return;
  busy = true;
  const v = ++version;
  try {
    const next = await exchange(payload);
    if (v === version) {
      $("dialog").close();
      render(next);
    }
  } catch (e) {
    if (v === version) {
      if (e.expired) signout();
      const msg = e.message + " · no new confirmation.";
      $("status").textContent = msg;
      if ($("dialog").open) {
        let error = $("dialog-error");
        if (!error) {
          error = el("p");
          error.id = "dialog-error";
          $("detail").append(error);
        }
        error.textContent = msg;
      }
    }
  } finally {
    busy = false;
  }
}
function part(id, value, build) {
  const signature = JSON.stringify(value);
  if (signatures.get(id) !== signature) {
    signatures.set(id, signature);
    $(id).replaceChildren(...build());
  }
}
function requestService(s) {
  const [ml, m] = field(
    "What would you like them to know? (optional)",
    "textarea",
  );
  const [pl, p] = field("Where should they meet you? (optional)", "input", 120);
  const rid = uid();
  modal(
    s.name,
    el("p", s.instructions),
    ml,
    pl,
    button("Preview request", () => {
      const body = {
        op: "request",
        id: rid,
        service: s.id,
        routing: s.routing,
        message: m.value,
        place: p.value,
        confirmed: true,
      };
      modal(
        "Review before sending",
        el("p", "To " + s.name),
        el("p", body.message || "No message entered"),
        el("p", body.place || "No meeting point entered"),
        el(
          "p",
          "Only this service receives your request. A staff member can accept it and reply.",
        ),
        button("Send request", () => send(body)),
        call(s.fallback, "Call service"),
      );
    }),
    call(s.fallback, "Call service"),
  );
}
function receipt(r, staff) {
  const row = el("article");
  row.append(
    el("h3", r.recipient),
    el(
      "p",
      r.status === "sent"
        ? "Sent · awaiting a responder"
        : (r.status === "accepted" ? "Accepted by " : "Closed by ") +
            r.responder,
    ),
  );
  if (r.message) row.append(el("p", r.message));
  if (r.place) row.append(el("p", "Meeting point · " + r.place));
  if (r.reply) row.append(el("p", "Staff reply · " + r.reply));
  row.append(
    el("p", "Updated " + stamp(r.updated), "muted"),
    call(r.fallback, "Fallback contact"),
  );
  if (staff && r.status !== "closed") {
    const ops =
      r.status === "sent" || r.reassignable
        ? ["accept"]
        : r.owner === data.actor
          ? ["reply", "close"]
          : [];
    for (const op of ops)
      row.append(
        button(
          {
            accept: "Accept request",
            reply: "Send an update",
            close: "Close request",
          }[op],
          () => {
            const [label, input] = field(
              "Reply visible to the requester",
              "textarea",
              400,
            );
            modal(
              "Update this request",
              label,
              button("Confirm", () =>
                send({ op, id: r.id, reply: input.value }),
              ),
            );
          },
        ),
      );
  }
  return row;
}
function privateCard() {
  const message = el("p", data.role.card, "card-text");
  modal("Show to staff", message);
}
function render(next) {
  if (data?.incidents?.some((old) => old.active && !next.incidents?.some((b) => b.id === old.id))) {
    schoolPanel(false);
    $("status").textContent = "Last school instruction retained. Check the district’s official channels for an update.";
    return;
  }
  data = next;
  available = next.on_duty;
  $("login").hidden = true;
  $("work").hidden = false;
  $("signout").hidden = false;
  $("status").textContent = "Last Jarvis response " + stamp(data.now);
  $("role").textContent = data.role.name;
  $("title").textContent = data.role.title;
  $("institution").textContent = data.site.name;
  $("drill").hidden = !data.site.drill;
  part("urgent", [data.site.emergency, data.site.drill], () => [
    call(data.site.emergency, "Urgent call"),
  ]);
  schoolPanel(true);
  part("notices", data.notices, () =>
    data.notices.length
      ? [
          el("h2", "Official notices"),
          ...data.notices.map((n) => {
            const article = el("article");
            article.append(
              el("h3", n.kind),
              el("p", n.wording),
              el(
                "p",
                n.issuer +
                  " · " +
                  stamp(n.issued) +
                  " · until " +
                  stamp(n.expires),
                "muted",
              ),
            );
            return article;
          }),
        ]
      : [],
  );
  const current = data.site.valid_until > data.now;
  part(
    "directory",
    [
      data.site,
      data.services,
      data.role.id,
      current,
      data.services.map((s) => s.staffed_until > data.now),
    ],
    () => {
      const nodes = [
        el("h2", "Get help here"),
        el("p", data.role.guide),
        button("Show a private message", privateCard),
      ];
      if (data.role.id === "elementary" && window.speechSynthesis)
        nodes.push(
          button("Read my choices aloud", () => {
            speechSynthesis.cancel();
            if (data.incidents?.some((b) => b.active)) return;
            speechSynthesis.speak(
              new SpeechSynthesisUtterance(
                data.role.guide +
                  " Your choices are " +
                  data.services.map((s) => s.name).join(", "),
              ),
            );
          }),
        );
      nodes.push(
        el("p", data.site.instructions),
        el(
          "p",
          (current ? "Reviewed by " : "Verification expired · ") +
            data.site.verifier +
            " · " +
            stamp(data.site.reviewed),
          "muted",
        ),
      );
      for (const s of data.services) {
        const item = el("article");
        item.append(
          el("h3", s.name),
          el("p", s.hours + " · " + s.accessibility),
          el("p", s.instructions),
        );
        if (s.staffed_until > data.now)
          item.append(
            el(
              "p",
              "Staffed waiting place · " +
                s.waiting_place +
                " · confirmed through " +
                stamp(s.staffed_until),
            ),
          );
        if (s.mode === "queue")
          item.append(
            el(
              "p",
              s.responders_online
                ? s.responders_online + " staff marked on duty at last update"
                : "No staff currently marked on duty. Use the fallback for time-sensitive help.",
            ),
          );
        if (s.mode === "queue" && current)
          item.append(
            button(
              data.role.id === "elementary"
                ? "Find a grown-up · " + s.name
                : "Request " + s.name,
              () => requestService(s),
            ),
          );
        item.append(call(s.fallback, "Call"));
        nodes.push(item);
      }
      return nodes;
    },
  );
  part("receipts", data.requests, () => [
    el("h2", "Your requests"),
    ...(data.requests.length
      ? data.requests.map((r) => receipt(r, false))
      : [el("p", "No requests in this session.")]),
    ...(data.shared ? [button("Finish and clear this screen", endKiosk)] : []),
  ]);
  part("queue", [data.staff, data.on_duty, data.queue], () =>
    data.staff
      ? [
          el("h2", "Staff response queue"),
          button(data.on_duty ? "Go off duty" : "Go on duty", () =>
            send({ op: "duty", available: !data.on_duty }),
          ),
          ...(data.queue.length
            ? data.queue.map((r) => receipt(r, true))
            : [el("p", "No requests for your assigned teams.")]),
        ]
      : [],
  );
  part("rolls", data.groups, () =>
    data.groups.flatMap((group) => {
      const root = el("article");
      root.append(el("h2", group.name));
      if (!group.roll) {
        root.append(
          button("Start roll call", () =>
            send({ op: "open_roll", group: group.id }),
          ),
        );
        return [root];
      }
      for (const mark of group.marks) {
        const item = el("article");
        item.append(
          el("h3", mark.name),
          el(
            "p",
            mark.state === "handoff" ? "Awaiting receiving adult" : mark.state === "unchecked" ? "Unconfirmed" : mark.state,
          ),
        );
        const update = (state, receiver = "") =>
          send({
            op: "mark",
            roll: group.roll,
            group: group.id,
            student: mark.student,
            state,
            receiver,
            revision: mark.revision,
          });
        item.append(
          el("p", mark.assistance ? "Assistance requested" : ""),
          button(mark.assistance ? "Assistance resolved" : "Needs assistance", () => update(mark.assistance ? "assistance_resolved" : "needs_assistance")),
          button("Present", () => update("present")),
          button("Unaccounted for", () => update("unaccounted")),
        );
        if (group.people.length)
          item.append(
            button("Request a handoff", () =>
              modal(
                "Choose receiving adult",
                ...group.people.map((p) =>
                  button(p.name, () => update("handoff", p.id)),
                ),
              ),
            ),
          );
        if (mark.state === "handoff" && mark.receiver === data.actor)
          item.append(button("Confirm with me", () => update("confirmed")));
        root.append(item);
      }
      root.append(
        button("Close roll call", () =>
          send({ op: "close_roll", group: group.id, roll: group.roll }),
        ),
      );
      return [root];
    }),
  );
  part("maintenance", data.maintenance?.revision, () =>
    data.maintenance
      ? [
          el("h2", "Verified directory"),
          button("Review directory", editDirectory),
        ]
      : [],
  );
  part("publisher", data.publisher, () =>
    data.publisher
      ? [
          el("h2", "Official notices"),
          button("Compose a notice", composeNotice),
          ...(data.role.id === "teacher" ? [button("Publish school incident", () => composeIncident())] : []),
        ]
      : [],
  );
}
function composeNotice() {
  const [wl, w] = field("Exact official wording", "textarea", 2000),
    [kl, k] = field("Notice type", "select"),
    [dl, d] = field("Expires in minutes");
  for (const name of [
    "Notice",
    "Emergency",
    "All clear",
    "Reunification",
    "Drill",
  ])
    k.append(new Option(name, name));
  d.type = "number";
  d.min = 1;
  d.max = 1440;
  d.value = 60;
  const box = el("fieldset");
  box.append(el("legend", "Audience"));
  const inputs = [];
  for (const [id, name] of Object.entries({
    elementary: "Elementary and families",
    middle: "Middle school",
    high: "High school",
    college: "College",
    teacher: "School staff",
    hospital_staff: "Hospital staff",
    patient: "Patients and visitors",
    family: "Parents and caregivers",
  })) {
    const l = el("label", name),
      c = el("input");
    c.type = "checkbox";
    c.value = id;
    l.prepend(c);
    box.append(l);
    inputs.push(c);
  }
  modal(
    "Compose official notice",
    el("p", "For a school emergency or all-clear, use Publish school incident or Update this incident."),
    kl,
    wl,
    dl,
    box,
    button("Preview notice", () => {
      const roles = inputs.filter((c) => c.checked).map((c) => c.value);
      const payload = {
        op: "notice",
        id: uid(),
        kind: k.value,
        wording: w.value,
        minutes: Number(d.value),
        roles,
      };
      modal(
        "Confirm publication",
        el("p", payload.kind + " · " + roles.join(", ")),
        el("p", payload.wording),
        el("p", "Expires in " + payload.minutes + " minutes"),
        button("Publish official wording", () => send(payload)),
      );
    }),
  );
}
$("access").onsubmit = (e) => {
  e.preventDefault();
  connect($("link").value.trim());
};
$("signout").onclick = signout;
for (const event of ["pointerdown", "keydown"])
  document.addEventListener(event, () => {
    lastUse = Date.now();
  });
document.addEventListener("visibilitychange", () => {
  if (document.hidden && data?.shared) endKiosk();
  else if (!document.hidden) refresh();
});
window.addEventListener("pagehide", signout);
if (location.hash) {
  const original = location.href;
  history.replaceState(null, "", location.pathname);
  connect(original);
}
setInterval(() => {
  if (data && Date.now() >= data.expires * 1000) {
    signout();
    $("status").textContent = "Institution access expired. Check the district’s official channels for current instructions.";
    return;
  }
  if (data?.shared && Date.now() - lastUse > 90000) endKiosk();
  else refresh();
}, 5000);

function editDirectory() {
  const original = data.maintenance;
  const fields = [];
  function control(parent, title, value, kind, max) {
    const [label, input] = field(title, kind, max);
    input.value = value;
    parent.append(label);
    return input;
  }
  const form = el("div");
  const emergency = control(
    form,
    "Urgent phone number",
    data.site.emergency,
    "input",
    16,
  );
  const instructions = control(
    form,
    "Approved institution instructions",
    data.site.instructions,
    "textarea",
    2500,
  );
  for (const s of original.services) {
    const group = el("details");
    group.append(el("summary", s.name));
    form.append(group);
    const inputs = {};
    for (const [key, label, max] of [
      ["name", "Recipient name", 160],
      ["hours", "Service hours and time zone", 160],
      ["accessibility", "Accessible options", 400],
      ["fallback", "Fallback phone number", 16],
      ["instructions", "Approved service guidance", 600],
      ["waiting_place", "Confirmed staffed waiting place", 120],
    ]) {
      inputs[key] = control(
        group,
        label,
        s[key] || "",
        key === "instructions" ? "textarea" : "input",
        max,
      );
    }
    const until = control(
      group,
      "Staffed place confirmed through (UTC, ISO date and time)",
      s.staffed_until ? new Date(s.staffed_until * 1000).toISOString() : "",
      "input",
      30,
    );
    fields.push(() => ({
      id: s.id,
      ...Object.fromEntries(
        Object.entries(inputs).map(([k, v]) => [k, v.value]),
      ),
      staffed_until: until.value ? Date.parse(until.value) / 1000 : 0,
    }));
  }
  const days = control(form, "Directory valid for days", 30, "input", 3);
  days.type = "number";
  days.min = 1;
  days.max = 365;
  modal(
    "Review institution directory",
    form,
    button("Preview directory review", () => {
      const services = fields.map((f) => f());
      if (services.some((s) => !Number.isFinite(s.staffed_until))) {
        form.prepend(
          el("p", "Enter a valid date and time for the staffed waiting place."),
        );
        return;
      }
      const body = {
        op: "directory",
        confirmed: true,
        revision: original.revision,
        emergency: emergency.value,
        instructions: instructions.value,
        days: Number(days.value),
        services,
      };
      modal(
        "Confirm directory verification",
        el("p", body.instructions),
        el("p", "Urgent phone · " + body.emergency),
        ...services.map((s) =>
          el(
            "p",
            s.name +
              " · " +
              s.fallback +
              " · " +
              s.hours +
              "\n" +
              s.instructions +
              "\n" +
              s.accessibility +
              (s.staffed_until
                ? "\n" + s.waiting_place + " · until " + stamp(s.staffed_until)
                : ""),
          ),
        ),
        el(
          "p",
          "Your name and the current time will be recorded as verifier for " +
            body.days +
            " days.",
        ),
        button("Verify and save directory", () => send(body)),
      );
    }),
  );
}

function schoolPanel(online) {
  const root = $("school-incident");
  if (!["elementary", "middle", "high", "college", "teacher", "family"].includes(data.role.id)) {
    root.replaceChildren();
    return;
  }
  const entries = data.incidents || [];
  const stale = entries.map((b) => Date.now() / 1000 >= b.review_at);
  part("school-incident", [entries, online, stale, data.role.id, data.site.drill], () => {
    const items = [el("h2", "School emergency help")];
    if (entries.some((b) => b.active)) window.speechSynthesis?.cancel();
    entries.forEach((b, i) => {
      const article = el("article", undefined, "bulletin");
      article.append(el("h3", (b.drill ? "DRILL · " : "") + phaseName(b.phase)),
        el("p", b.wording, "official-wording"),
        el("p", b.issuer + " · issued " + stamp(b.issued) + " · received by Jarvis " + stamp(b.received), "muted"));
      if (!b.active && b.phase !== "all_clear" && b.clear_wording) article.append(el("p", "Official all-clear · " + b.clear_issuer + " · " + stamp(b.clear_issued)), el("p", b.clear_wording));
      if (b.active && (stale[i] || !online)) article.append(el("p", "Last confirmed instruction. Consult the school’s other official channels for updates. An official all-clear is still outstanding."));
      if (data.publisher && data.role.id === "teacher" && b.office) article.append(button("Update this incident", () => composeIncident(b)));
      items.push(article);
    });
    if (!entries.length) items.push(el("p", "No verified school incident is displayed. Follow staff and first responders if you need help now."));
    if (data.role.id === "family") items.push(el("p", "Wait for district pickup instructions. The school verifies release through its reunification process."));
    if (data.role.id === "teacher") items.push(el("p", "When safe, record firsthand observations in your assigned class roll. No response stays unconfirmed."));
    items.push(button("I heard shots · what do I do?", () => {
      window.speechSynthesis?.cancel();
      modal(data.site.drill ? "DRILL · School emergency help" : "School emergency help",
        ...entries.filter((b) => b.active).flatMap((b) => [el("p", b.wording, "official-wording"), el("p", b.issuer + " · " + stamp(b.issued))]),
        el("p", data.role.id === "elementary" ? "Get to safety. Listen to your teacher or an emergency helper. Tell them what you heard when you can." : "Focus on getting to safety. Follow instructions from school staff and first responders."),
        el("p", "In the U.S., call 911 as soon as it is safe. If you cannot safely speak, text 911 where available. Give the school name, your location and what you heard or saw."),
        call("911", "Call 911 (U.S.)"));
    }));
    return items;
  });
}

function phaseName(phase) {
  return {emergency:"School emergency",update:"Official update",reunification:"Reunification",all_clear:"Official all-clear"}[phase];
}

function composeIncident(current) {
  const [label, wording] = field("Exact instruction for all school audiences", "textarea", 2000);
  const [phaseLabel, phase] = field("Bulletin type", "select");
  const phases = current ? (current.active ? ["update","reunification","all_clear"] : ["reunification"]) : ["emergency"];
  phases.forEach((p) => phase.append(new Option(phaseName(p), p)));
  const [timeLabel, minutes] = field("Review again in minutes");
  minutes.type = "number"; minutes.min = "1"; minutes.max = "1440"; minutes.value = "30";
  const overrides = [];
  const details = el("details"); details.append(el("summary", "School-approved wording for a specific audience"));
  for (const [id, name] of Object.entries({elementary:"Elementary children",middle:"Middle school",high:"High school",college:"College",teacher:"School staff",family:"Families and caregivers"})) {
    const [l, input] = field(name, "textarea", 2000);
    details.append(l); overrides.push([id,input]);
  }
  modal((data.site.drill ? "DRILL · " : "") + "Publish school incident", phaseLabel, label, details, timeLabel,
    button("Preview bulletin", () => {
      if (!wording.value.trim() || !minutes.checkValidity() || !minutes.value) return;
      const issued = Math.floor(Date.now()/1000);
      const audiences = Object.fromEntries(overrides.filter(([,v]) => v.value.trim()).map(([id,v]) => [id,v.value]));
      const bulletin = {incident:current?.id || uid(), revision:(current?.revision || 0)+1, phase:phase.value,
        issued, review_at:issued + Number(minutes.value)*60, wording:wording.value, audiences, drill:data.site.drill};
      modal((bulletin.drill ? "DRILL · " : "") + phaseName(bulletin.phase), el("p", bulletin.wording),
        ...Object.entries(audiences).map(([role, text]) => el("p", role + " · " + text)),
        el("p","Audience · school students, staff and family accounts. " + (bulletin.phase === "all_clear" ? "Publishing explicitly ends this incident." : "The review time does not end the incident.")),
        button("Publish official bulletin", () => send({op:"school_incident",bulletin})));
    }));
}
