"use strict";
const byId = id => document.getElementById(id);
const options = [
  ...document.querySelectorAll(".modes button")
];

const studies = {
  restore: {
    file: "recovery",
    title: "Can the restored app recognize the retry?",
    intro: "Both copies had the same ticket and creation event before replay. Only the first backup included the link between the key and the ticket.",
    choices: [["complete","Full backup"], ["missing_keys","Retry keys omitted"]],
    read: (data, key) => data.restores.find(row => row.case === key),
    result(row) {
      return {
        label: "HTTP " + row.retry_http,
        expected: 1, tickets: row.tickets_after,
        metrics: [[row.original_id,"Original ID"], [row.returned_id,"Returned ID"], [row.events_after,"Events"]],
        detail: row.same_ticket
          ? "The key still pointed at ticket #" + row.original_id + ". The retry returned that ticket and left its history alone."
          : "The original ticket was still there. Without the key, the application treated the retry as a new request and created ticket #" + row.returned_id + "."
      };
    }
  },
  rollout: {
    file: "compatibility",
    title: "Does the rollback version understand the key?",
    intro: "The arrows show which build handled the first call and which handled the retry. Each pair ran against a fresh database. The old build ignored retry keys.",
    choices: [["new_new","New → New"], ["new_old","New → Old"], ["old_new","Old → New"], ["old_old","Old → Old"]],
    read: (data, key) => data.find(row => row.first + "_" + row.retry === key),
    result(row) {
      return {
        label: "Sequential requests",
        expected: 1, tickets: row.tickets,
        metrics: [[row.retry_http,"Retry HTTP"], [row.tickets,"Tickets"], [row.creation_events,"Events"]],
        detail: row.first === "old" ? "The first build never saved the key. There was no mapping to recover on the second call." :
          row.retry === "old" ? "The new build recorded the key. The older build never looked it up, so the retry created a second ticket." :
          "Both builds understood the same key. The second request returned the existing ticket."
      };
    }
  },
  race: {
    file: "live_pair",
    title: "What if two servers get the same request?",
    intro: "Five separate requests for help, each sent to both servers at once. The clients started together. The order in which the database received them could vary.",
    choices: [["new_new","Two new servers"],["new_old","One new, one old"]],
    read: (data, key) => data.find(row => row.writers === key),
    result(row) {
      const run = row.simultaneous, reply = row.delayed_reply;
      return {
        label: "Two clients per key",
        expected: run.intents, tickets: run.tickets,
        metrics: [[run.requests,"API calls"], [run.tickets,"Tickets"], [run.creation_events,"Events"]],
        detail: (run.tickets === run.intents ? "The servers agreed on one ticket per key." : "The older server ignored the key and the pair produced two tickets per request.") +
          " In a separate test the client delayed reading the first reply. The first call created #" + reply.original_id + " and the retry returned #" + reply.retry_id + "."
      };
    }
  }
};

function present({label,expected,tickets,metrics,detail}) {
  const values = [expected,tickets,...metrics.map(item=>item[0])];
  if (values.some(n=>!Number.isSafeInteger(n) || n < 0) || tickets < expected || tickets > 100) {
    throw Error("Invalid counts");
  }
  byId("label").textContent=label;
  byId("verdict").textContent=tickets + (tickets === 1 ? " ticket" : " tickets") + " · " +
    (tickets===expected ? "as expected" : (tickets-expected)+" extra");
  byId("verdict").classList.toggle("warn", tickets!==expected);
  document.querySelector(".stripe").replaceChildren(...Array.from({length:tickets},(_,i)=>{
    const mark=document.createElement("i");
    if(i>=expected) mark.className="more";
    return mark;
  }));
  byId("metrics").replaceChildren(...metrics.map(([value, name])=>{
    const col=document.createElement("div");
    const number=document.createElement("strong"), desc=document.createElement("span");
    number.textContent=value;
    desc.textContent=name;
    col.append(number,desc);
    return col;
  }));
  byId("explain").textContent=detail;
  byId("result").hidden=false;
}

let generation=0;
async function loadStudy(mode) {
  const version=++generation, study=studies[mode];
  for(const b of options) b.setAttribute("aria-pressed",String(b.dataset.mode===mode));
  byId("title").textContent=study.title;
  byId("intro").textContent=study.intro;
  byId("choices").replaceChildren();
  byId("result").hidden=true;
  const url="examples/"+study.file+".json";
  byId("raw").href=url;
  try {
    const response=await fetch(url);
    if(!response.ok) throw Error("Missing capture");
    const data=await response.json();
    if(version!==generation) return;
    const rows=study.choices.map(([key])=>study.result(study.read(data,key)));
    const buttons=study.choices.map(([,text],index)=>{
      const btn=document.createElement("button");
      btn.textContent=text;
      btn.onclick=()=>{
        for(const b of buttons) b.setAttribute("aria-pressed",String(b===btn));
        present(rows[index]);
      };
      return btn;
    });
    byId("choices").append(...buttons);
    buttons[0].click();
  } catch {
    if(version!==generation) return;
    byId("result").hidden=true;
    byId("choices").replaceChildren();
    byId("intro").textContent=location.protocol==="file:"
      ? "Open the hosted lab or serve this folder locally over HTTP to load the results."
      : "The capture could not be loaded. Try this tab again or open the JSON below.";
  }
}
options.forEach(b=>b.onclick=()=>loadStudy(b.dataset.mode));
loadStudy("restore");
