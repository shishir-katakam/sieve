(() => {
  const $ = (id) => document.getElementById(id);
  const state = {file:null, b64:"", schema:null, role:"member"};
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const say = (s, bad=false) => { $("advancedNotice").textContent=s; $("advancedNotice").dataset.error=String(bad); };
  const b64 = (bytes) => { let s=""; for(let i=0;i<bytes.length;i+=32768) s+=String.fromCharCode(...bytes.subarray(i,i+32768)); return btoa(s); };
  async function req(url, method="GET", body=null) {
    const res=await fetch(url,{method,credentials:"same-origin",headers:body?{"Content-Type":"application/json"}:{},body:body?JSON.stringify(body):undefined});
    const data=await res.json().catch(()=>({}));
    if(!res.ok) throw new Error(data.detail || "Request failed ("+res.status+")");
    return data;
  }
  async function read(file) {
    if(!file || file.size>1000000) throw new Error("Choose a file up to 1 MB.");
    const bytes=new Uint8Array(await file.arrayBuffer());
    state.file=file; state.b64=b64(bytes); state.schema=null;
    $("advancedProfile").textContent=file.name+" · "+file.size.toLocaleString()+" bytes";
    $("advancedMissing").replaceChildren(); $("advancedPlan").disabled=true;
    $("advancedReview").replaceChildren(); $("advancedExports").hidden=true;
  }
  function renderSchema(schema, mapping={}) {
    state.schema=schema;
    const cols=Object.entries(schema||{});
    const changed=Object.entries(mapping).filter(([source,target])=>source!==target);
    $("advancedProfile").innerHTML="<b>"+cols.length+" inferred columns</b>"+
      (changed.length?"<p><b>Header mapping:</b> "+changed.map(([source,target])=>esc(source)+" → "+esc(target)).join(" · ")+"</p>":"")+
      "<table><thead><tr><th>Column</th><th>Type</th><th>Missing</th><th>Masked sample</th></tr></thead><tbody>"+
      cols.map(([k,v])=>"<tr><td>"+esc(k)+"</td><td>"+esc(v.type)+"</td><td>"+v.missing+"</td><td>"+esc((v.sample||[]).join(", "))+"</td></tr>").join("")+"</tbody></table>";
    $("advancedMissing").innerHTML=cols.map(([k,v])=>"<label>"+esc(k)+"<select data-missing='"+esc(k)+"'><option value=''>Leave blank</option>"+
      (v.type==="numeric"?"<option value='mean'>Mean</option><option value='median'>Median</option>":"")+
      "<option value='mode'>Mode</option><option value='Unknown'>Unknown</option></select></label>").join("");
  }
  function missing() {
    const out={}; document.querySelectorAll("[data-missing]").forEach(s=>{if(s.value)out[s.dataset.missing]=s.value;}); return out;
  }
  function table(headers, rows, held=false) {
    if(!rows || !rows.length) return "<p>No records.</p>";
    const hs=held?["Record","Reason",...headers]:headers;
    return "<div class='advanced-table-wrap'><table><thead><tr>"+hs.map(h=>"<th>"+esc(h)+"</th>").join("")+"</tr></thead><tbody>"+
      rows.slice(0,12).map(r=>"<tr>"+(held?[r.record,r.reason,...(r.values||[])]:headers.map(h=>r[h]??"")).map(v=>"<td>"+esc(v)+"</td>").join("")+"</tr>").join("")+
      "</tbody></table></div>";
  }
  async function inspect() {
    if(!state.file) throw new Error("Choose a file first.");
    say("Inspecting file and inferring types…");
    const d=await req("/advanced/profile","POST",{filename:state.file.name,content_b64:state.b64});
    renderSchema(d.schema,d.schema_mapping); $("advancedPlan").disabled=false;
    say(d.rows+" rows inspected. Choose any missing-value strategies, then build a preview.");
  }
  async function plan() {
    if(!state.schema || !state.file) throw new Error("Inspect the file first.");
    $("advancedPlan").disabled=true; say("Building cleaning preview…");
    try {
      const d=await req("/advanced/plan","POST",{filename:state.file.name,content_b64:state.b64,goal:$("advancedGoal").value,date_order:$("advancedDateOrder").value,missing:missing(),use_fuzzy:$("advancedFuzzy").checked});
      const q=d.quality, headers=Object.keys(d.schema||{});
      $("advancedReview").innerHTML="<div class='between'><h3>Preview · "+esc(d.filename)+"</h3><span class='advanced-role'>"+esc(d.status.replaceAll("_"," "))+"</span></div>"+
        "<div class='advanced-metrics'><div class='advanced-metric'><strong>"+q.records_before+" → "+q.records_after+"</strong><small>Records before / after</small></div>"+
        "<div class='advanced-metric'><strong>"+q.completeness_before+"% → "+q.completeness_after+"%</strong><small>Completeness</small></div>"+
        "<div class='advanced-metric'><strong>"+d.duplicates_removed+"</strong><small>Duplicates removed</small></div>"+
        "<div class='advanced-metric'><strong>"+q.missing_filled+"</strong><small>Missing values filled</small></div></div>"+
        "<p><b>Types:</b> "+Object.entries(d.schema).map(([k,v])=>esc(k)+": "+esc(v.type)).join(" · ")+"</p>"+
        (Object.entries(d.schema_mapping||{}).some(([a,b])=>a!==b)?"<p><b>Header mapping:</b> "+Object.entries(d.schema_mapping).filter(([a,b])=>a!==b).map(([a,b])=>esc(a)+" → "+esc(b)).join(" · ")+"</p>":"")+
        "<p><b>Invalid / review counts:</b> "+Object.entries(d.invalid_counts||{}).map(([k,v])=>esc(k)+" "+v).join(" · ")+"</p>"+
        "<p><b>PII detected (masked in export):</b> "+Object.entries(d.pii||{}).map(([k,v])=>esc(k)+" "+v).join(" · ")+"</p>"+
        (d.instruction?.status==="compiled"?"<p><b>Typed custom rule:</b> "+esc(JSON.stringify(d.instruction.operation))+"</p>":d.instruction?.status==="unsupported"?"<p class='advanced-error'><b>Custom instruction not applied:</b> Sieve could not safely compile this sentence into a typed rule. The standard cleaning steps still run; change the instruction to a supported numeric row filter before approval.</p>":"")+
        "<details open><summary>Accepted preview</summary>"+table(headers,d.preview.accepted)+"</details>"+
        "<details><summary>Held rows</summary>"+table(headers,d.preview.held,true)+"</details>"+
        "<details><summary>Warnings on accepted rows ("+(d.preview.flagged||[]).length+")</summary><pre>"+esc(JSON.stringify(d.preview.flagged||[],null,2))+"</pre></details>"+
        "<details><summary>Missing-value fills ("+(d.preview.filled||[]).length+")</summary><pre>"+esc(JSON.stringify(d.preview.filled||[],null,2))+"</pre></details>"+
        "<details><summary>Operations</summary><pre>"+esc(JSON.stringify(d.operations,null,2))+"</pre></details>"+
        (d.role==="admin"?"<button class='primary' id='advancedApprove'>Approve and save version</button>":"<p>Waiting for administrator approval. The preview shows masked values.</p>");
      if(d.role==="admin") $("advancedApprove").onclick=()=>approve(d.ref).catch(e=>say(e.message,true));
      state.ref=d.ref; $("advancedExports").hidden=true;
      say(d.role==="admin"?"Review the preview, then approve it.":"Preview ready. An admin must approve this dataset.");
      if(state.role==="admin") loadPending().catch(()=>{});
    } finally { $("advancedPlan").disabled=false; }
  }
  async function approve(ref) {
    say("Approving and saving dataset version…");
    const d=await req("/advanced/approve","POST",{ref});
    renderExports(d.version.id); $("advancedExports").hidden=false;
    say("Approved. Version "+d.version.id.slice(0,10)+" saved.");
    await loadVersions(); await loadPending();
  }
  async function download(id, fmt) {
    const d=await req("/advanced/export/"+encodeURIComponent(id)+"/"+fmt);
    const bytes=Uint8Array.from(atob(d.data_b64),c=>c.charCodeAt(0));
    const url=URL.createObjectURL(new Blob([bytes],{type:d.content_type}));
    const a=document.createElement("a"); a.href=url; a.download=d.filename; document.body.append(a); a.click(); a.remove(); URL.revokeObjectURL(url);
  }
  function renderExports(id) {
    const choices=[["CSV","csv"],["Excel","xlsx"],["JSON","json"],["SQL","sql"],["PDF report","pdf"],["Held rows","held-csv"]];
    $("advancedExports").innerHTML=choices.map(x=>"<button class='outline' data-exp='"+x[1]+"'>"+x[0]+"</button>").join("");
    $("advancedExports").querySelectorAll("[data-exp]").forEach(b=>b.onclick=()=>download(id,b.dataset.exp).catch(e=>say(e.message,true)));
  }
  async function loadPending() {
    if(state.role!=="admin") return;
    const d=await req("/advanced/pending"), root=$("advancedPending");
    if(!d.pending.length){root.textContent="No pending submissions.";return;}
    root.innerHTML=d.pending.map(x=>"<div class='advanced-item'><b>"+esc(x.filename)+"</b><p>From "+esc(x.uploader)+" · "+x.quality.records_before+" rows · "+x.quality.records_after+" accepted · "+x.quality.duplicates_removed+" duplicates</p>"+
      "<p>"+Object.entries(x.schema||{}).map(([k,v])=>esc(k)+": "+esc(v.type)).join(" · ")+"</p>"+
      (Object.entries(x.schema_mapping||{}).some(([a,b])=>a!==b)?"<p><b>Header mapping:</b> "+Object.entries(x.schema_mapping).filter(([a,b])=>a!==b).map(([a,b])=>esc(a)+" → "+esc(b)).join(" · ")+"</p>":"")+
      (x.instruction?.status==="compiled"?"<p><b>Typed rule:</b> "+esc(JSON.stringify(x.instruction.operation))+"</p>":x.instruction?.status==="unsupported"?"<p class='advanced-error'>Custom instruction was not compiled and will not run: "+esc(x.instruction.text)+"</p>":"")+
      "<details><summary>Masked accepted preview</summary><pre>"+esc(JSON.stringify(x.preview.accepted,null,2))+"</pre></details>"+
      "<details><summary>Masked held preview</summary><pre>"+esc(JSON.stringify(x.preview.held,null,2))+"</pre></details>"+
      "<details><summary>Warnings on accepted rows ("+(x.preview.flagged||[]).length+")</summary><pre>"+esc(JSON.stringify(x.preview.flagged||[],null,2))+"</pre></details>"+
      "<details><summary>Missing-value fills ("+(x.preview.filled||[]).length+")</summary><pre>"+esc(JSON.stringify(x.preview.filled||[],null,2))+"</pre></details>"+
      "<button class='primary' data-approve='"+x.ref+"'>Approve</button><button class='outline' data-reject='"+x.ref+"'>Reject</button></div>").join("");
    root.querySelectorAll("[data-approve]").forEach(b=>b.onclick=()=>approve(b.dataset.approve).catch(e=>say(e.message,true)));
    root.querySelectorAll("[data-reject]").forEach(b=>b.onclick=async()=>{try{await req("/advanced/reject","POST",{ref:b.dataset.reject});say("Submission rejected.");await loadPending();}catch(e){say(e.message,true);}});
  }
  async function loadVersions() {
    const d=await req("/advanced/versions"), root=$("advancedVersions");
    if(!d.versions.length){root.textContent="No approved datasets yet.";return;}
    root.innerHTML=d.versions.map(v=>"<div class='advanced-item'><b>"+esc(v.filename)+"</b><p>"+new Date(v.created*1000).toLocaleString()+" · "+v.quality.records_after+" accepted · "+v.quality.completeness_after+"% complete · "+esc(v.uploader)+"</p>"+
      "<button class='outline' data-ver='"+v.id+"' data-fmt='xlsx'>Excel</button><button class='outline' data-ver='"+v.id+"' data-fmt='json'>JSON</button><button class='outline' data-ver='"+v.id+"' data-fmt='pdf'>PDF</button>"+
      (state.role==="admin"?"<button class='outline' data-rollback='"+v.id+"'>Rollback</button>":"")+"</div>").join("");
    root.querySelectorAll("[data-ver]").forEach(b=>b.onclick=()=>download(b.dataset.ver,b.dataset.fmt).catch(e=>say(e.message,true)));
    root.querySelectorAll("[data-rollback]").forEach(b=>b.onclick=async()=>{try{const r=await req("/advanced/rollback","POST",{ref:b.dataset.rollback});say("Rollback created: "+r.version.id.slice(0,10));await loadVersions();}catch(e){say(e.message,true);}});
  }
  async function loadSchedules() {
    const d=await req("/advanced/schedules");
    $("advancedSchedules").innerHTML=d.schedules.map(s=>"<div class='advanced-item'><b>"+esc(s.name)+"</b><p>Next run "+new Date(s.next_run*1000).toLocaleString()+" · "+(s.enabled?"Enabled":"Disabled")+"</p>"+(s.last_error?"<p>"+esc(s.last_error)+"</p>":"")+"</div>").join("")||"No weekly policies.";
    $("advancedScheduleSelect").innerHTML=d.schedules.filter(s=>s.enabled).map(s=>"<option value='"+s.id+"'>"+esc(s.name)+"</option>").join("");
  }
  async function loadMembers() {
    const d=await req("/advanced/members");
    $("advancedMembers").innerHTML=d.members.map(m=>"<div>"+esc(m.username)+" · "+esc(m.role)+"</div>").join("");
  }
  async function loadInbox() {
    const d=await req("/advanced/inbox");
    $("advancedInboxStatus").innerHTML=d.files.map(x=>"<div class='advanced-item'><b>"+esc(x.filename)+"</b><p>"+esc(x.schedule)+" · "+new Date(x.created*1000).toLocaleString()+" · "+(x.processed?"Processed":"Queued")+(x.uploader?" · "+esc(x.uploader):"")+"</p>"+(x.error?"<p class='advanced-error'>"+esc(x.error)+"</p>":"")+"</div>").join("")||"No scheduled uploads.";
  }
  async function createSchedule() {
    const name=$("advancedScheduleName").value.trim(); if(!name) throw new Error("Enter a policy name.");
    const d=await req("/advanced/schedules","POST",{name,goal:$("advancedGoal").value,date_order:$("advancedDateOrder").value,missing:missing(),use_fuzzy:$("advancedFuzzy").checked});
    say("Weekly policy created. First run: "+new Date(d.next_run*1000).toLocaleString()); await loadSchedules();
  }
  async function queueFile() {
    const file=$("advancedQueueFile").files[0], sid=$("advancedScheduleSelect").value;
    if(!file||!sid) throw new Error("Choose a file and a weekly policy.");
    await req("/advanced/inbox","POST",{schedule_id:sid,filename:file.name,content_b64:b64(new Uint8Array(await file.arrayBuffer()))});
    $("advancedQueueFile").value=""; say("File queued for the next weekly policy run.");
  }
  async function createMember() {
    const username=$("advancedUsername").value.trim(), password=$("advancedPassword").value;
    await req("/advanced/members","POST",{username,password});
    $("advancedUsername").value=""; $("advancedPassword").value=""; say("Member account created."); await loadMembers();
  }
  async function init() {
    try {
      const s=await req("/session"); state.role=s.account?.role||"member"; $("advancedRole").textContent=state.role.toUpperCase();
      if(state.role==="admin") {$("advancedAdmin").hidden=false;await Promise.all([loadPending(),loadMembers()]);}
      await loadSchedules();
      await Promise.all([loadInbox(),loadVersions()]);
    } catch(e) { say("Sign in to use the expanded data workspace.",true); }
  }
  document.addEventListener("DOMContentLoaded",()=>{
    $("advancedFile").onchange=e=>read(e.target.files[0]).catch(x=>say(x.message,true));
    $("advancedInspect").onclick=()=>inspect().catch(e=>say(e.message,true));
    $("advancedPlan").onclick=()=>plan().catch(e=>say(e.message,true));
    $("advancedLoadPending").onclick=()=>loadPending().catch(e=>say(e.message,true));
    $("advancedLoadVersions").onclick=()=>loadVersions().catch(e=>say(e.message,true));
    $("advancedCreateSchedule").onclick=()=>createSchedule().catch(e=>say(e.message,true));
    $("advancedQueueUpload").onclick=()=>queueFile().then(loadInbox).catch(e=>say(e.message,true));
    $("advancedRefreshInbox").onclick=()=>loadInbox().catch(e=>say(e.message,true));
    $("advancedCreateMember").onclick=()=>createMember().catch(e=>say(e.message,true));
    init();
  });
})();
