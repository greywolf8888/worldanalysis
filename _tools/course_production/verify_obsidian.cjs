// Open a copy of this delivery in an isolated Obsidian profile and test the real reading view.
const fs = require("node:fs/promises");
const { createReadStream } = require("node:fs");
const { createHash } = require("node:crypto");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { setTimeout: delay } = require("node:timers/promises");

function resourceImagePath(resource, vault, course) {
  try {
    const uri = new URL(resource);
    if (!["app:", "file:"].includes(uri.protocol)) return null;
    let source = decodeURIComponent(uri.pathname).replaceAll("\\", "/");
    const base = vault.replaceAll("\\", "/").replace(/\/$/, "");
    if (/^\/[a-z]:\//i.test(source)) source = source.slice(1);
    const same = value => /^[a-z]:\//i.test(base) ? value.toLowerCase() : value;
    if (!same(source).startsWith(same(base + "/"))) return null;
    const relative = source.slice(base.length + 1);
    if (!same(relative).startsWith(same(course + "/"))) return null;
    const result = relative.slice(course.length + 1);
    if (result.split("/").some(part => !part || part === "." || part === "..")) return null;
    return result;
  } catch { return null; }
}

function linkedFilename(href) {
  const filename = decodeURIComponent(href.split("#", 1)[0]);
  return /\.md$/i.test(filename) ? filename : decodeURIComponent(href);
}

function companionProse(body) {
  let fence;
  return body.replace(/<!--[\s\S]*?-->/g, "").split("\n").filter(line => {
    const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
    if (fence) {
      if (marker && marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2].trim()) fence = null;
      return false;
    }
    if (!marker) return true;
    fence = marker[1];
    return false;
  }).join("\n");
}

async function prepareNote(vault, cases, folder, preview, rel, companion = null, publishedCompanions = {}, readerRevision = false) {
  const name = path.basename(folder);
  const note = path.join(preview, rel);
  const body = await fs.readFile(note, "utf8");
  const published = companion?.published;
  const linkBody = companion && companion.literal!==null ? "" : published ? companionProse(body) : body;
  const vaultNote = path.join(vault, name, rel);
  if (!published) {
    await fs.mkdir(path.dirname(vaultNote), {recursive:true});
    await fs.writeFile(vaultNote, body);
  }
  const images = new Set();
  const localLinks = new Map();
  const originals = new Set();
  if (published) {
    for (const match of linkBody.matchAll(/(!?)\[[^\]\n]*\]\((<[^<>\r\n]+>|[^)\r\n]+)\)/g)) {
      const href = match[2].replace(/^<|>$/g, "");
      if (/^(?:https?:|#)/i.test(href)) continue;
      const destination = path.posix.join(path.posix.dirname(rel), linkedFilename(href));
      if (!Object.hasOwn(publishedCompanions, destination)) throw Error("配套入口未列入同版清单 " + destination);
      if (match[1] && /\.(?:png|jpe?g|webp|gif|svg|bmp|avif)$/i.test(destination)) images.add(path.posix.basename(destination));
      if (!match[1]) originals.add(decodeURIComponent(href));
    }
  }
  const courseLinks = published ? "" : linkBody;
  const addImage = file => {
    if (!file.startsWith(path.join(preview, "课件", "原图") + path.sep)) throw Error("Unexpected image " + file);
    images.add(path.basename(file));
    localLinks.set(file, path.relative(preview, file));
  };
  for (const match of courseLinks.matchAll(/!\[\[([^|\]]+\.png)(?:\|[0-9]+)?\]\]/g)) {
    if (!match[1].startsWith(name + "/课件/原图/")) throw Error("Unexpected image " + match[1]);
    addImage(path.resolve(preview, match[1].slice(name.length + 1)));
  }
  for (const match of courseLinks.matchAll(/!\[[^\]\n]+\]\(([^)\n]+)\)/g)) {
    addImage(path.resolve(path.dirname(note), decodeURIComponent(match[1])));
  }
  const noteLinks = /\]\((<[^<>\r\n]+>|[^)\r\n]+)\)/g;
  for (const match of courseLinks.matchAll(noteLinks)) {
    const href = match[1].replace(/^<|>$/g, "");
    if (!companion && !/^(?:\.|%2e){2}(?:\/|%2f)/i.test(href)) continue;
    if (companion && /^(?:[a-z]+:|#)/i.test(href)) continue;
    const relativeUrl = decodeURIComponent(href);
    const relativeFile = linkedFilename(href);
    if (!companion && relativeFile.startsWith("../配套资料/")) {
      if (!Object.hasOwn(publishedCompanions, relativeFile.slice(3))) throw Error("配套资料未随同版验收 " + relativeFile);
      originals.add(relativeUrl);
      continue;
    }
    const file = path.resolve(path.dirname(path.join(folder, rel)), relativeFile);
    if (!file.startsWith(path.join(folder, companion ? "配套资料" : "原始资料") + path.sep))
      throw Error("Source escapes course " + file);
    originals.add(path.posix.normalize(relativeUrl));
    localLinks.set(file, path.relative(folder, file));
  }
  for (const [file, relative] of localLinks) {
    const dest = path.join(vault, name, relative);
    await fs.mkdir(path.dirname(dest), {recursive:true});
    try {
      await fs.link(file, dest);
    } catch (error) {
      if (["EXDEV", "ENOTSUP", "EPERM"].includes(error.code)) await fs.copyFile(file, dest);
      else if (error.code !== "EEXIST") throw error;
    }
  }
  const provenance = readerRevision ? [] : [...linkBody.matchAll(/<!-- (段落出处|配图出处) (.+?) -->/g)];
  if (!companion && !readerRevision && (!provenance.some(match => match[1] === "段落出处") ||
      provenance.filter(match => match[1] === "配图出处").length < images.size)) {
    throw Error("缺少隐藏的出处记录 " + note);
  }
  cases.set(name + "/" + rel, {name, images:[...images], urls:[...originals],
    provenance:provenance.map(match => match[2].replace(/\s+/g, " ").replaceAll("&#45;", "-")),
    bodyCharacters:body.length,
    digest:createHash("sha256").update(body).digest("hex"),
    appendices:[...body.matchAll(/^> \[!info\]- (原课与配套资料|有声原课与工具入口)$/gm)].map(match => match[1]),
    formula:!companion && /\$\$[\s\S]+?\$\$/.test(body),code:/^(?:\x60{3}|~{3})\w+/m.test(body),
    table:!companion && /^\|.*\|\s*$/m.test(body), companion});
}

async function fileDigest(file) {
  const digest = createHash("sha256");
  for await (const data of createReadStream(file)) digest.update(data);
  return digest.digest("hex");
}

async function preparePublishedCompanions(vault, folder, preview, location, receiptPath) {
  const manifestPath = receiptPath || path.join(preview, "companion-outputs.json");
  const manifest = await fs.readFile(manifestPath, "utf8").then(JSON.parse, error => {
    if (!receiptPath && error.code === "ENOENT") return null;
    throw error;
  });
  const proofs = receiptPath ? manifest?.review?.snapshot?.companions : manifest?.companions;
  if (!proofs) return {};
  if (typeof proofs !== "object" || Array.isArray(proofs)) throw Error("配套资料清单格式不符");
  for (const [relative, digest] of Object.entries(proofs)) {
    const parts = relative.split("/");
    if (parts.length < 2 || parts[0] !== "配套资料" || parts.some(part => !part || part === "." || part === ".." || /[\\:\0]/.test(part))
        || typeof digest !== "string" || !/^[a-f0-9]{64}$/.test(digest)) throw Error("无效的同版配套入口 " + relative);
    const source = path.join(location, ...parts);
    if (!source.startsWith(path.join(location, "配套资料") + path.sep) || await fs.realpath(source) !== source) {
      throw Error("配套资料入口超出同版目录 " + source);
    }
    const destination = path.join(vault, path.basename(folder), ...parts);
    await fs.mkdir(path.dirname(destination), {recursive: true});
    await fs.copyFile(source, destination);
    if (await fileDigest(destination) !== digest) throw Error("配套资料与同版验收指纹不符 " + relative);
  }
  return {proofs, readCompanions: !receiptPath || Boolean(manifest.obsidian?.companion_reading)
    || process.env.WORLDANALYSIS_OBSIDIAN_RECHECK_COMPANIONS === "1"};
}

async function preparePublishedNotes(vault, cases, folder, proofs) {
  const course = path.join(vault, path.basename(folder));
  for (const relative of Object.keys(proofs).filter(name => /\.md$/i.test(name))) {
    const body = await fs.readFile(path.join(course, relative), "utf8");
    if (!body.trim()) throw Error("配套阅读稿无可读内容 " + relative);
    const literal = /^#[^\n]+\n\n(`{3,})text\n([\s\S]*)\n\1\n$/.exec(body);
    await prepareNote(vault, cases, folder, course, relative, {
      published: relative,
      literal: literal ? literal[2].replace(/\r\n/g, "\n") : null,
      tables: !literal && /^\|.*\|\s*$/m.test(companionProse(body)) ? 1 : 0,
    }, proofs);
  }
}

async function prepareCompanions(vault, cases, folder) {
  const manifest = JSON.parse(await fs.readFile(path.join(folder, "配套资料清单.json"), "utf8"));
  if (manifest.schema!==1 || manifest.kind!=="companion_stage" || !manifest.materials?.length)
    throw Error("缺少配套资料清单");
  for (const material of manifest.materials) {
    const files = [[material.original,material.source_sha256],[material.preview,material.preview_sha256]];
    for (const [relative, expected] of files) {
      const file=typeof relative==="string" && path.resolve(folder,relative);
      if (!file || !file.startsWith(path.join(folder,"配套资料")+path.sep) || await fs.realpath(file)!==file
          || createHash("sha256").update(await fs.readFile(file)).digest("hex")!==expected)
        throw Error("配套资料与清单不一致");
    }
    const literal = material.preview_structure.representation==="complete_literal_text";
    const body = literal ? await fs.readFile(path.join(folder,material.preview),"utf8") : "";
    const literalBlock=literal ? /^#[^\n]+\n\n(\x60{3,})text\n([\s\S]*)\n\1\n$/.exec(body) : null;
    if (literal && !literalBlock) throw Error("缺少完整可复制的文字原稿");
    const expectedText = literal ? literalBlock[2].replace(/\r\n/g,"\n") : null;
    await prepareNote(vault,cases,folder,folder,material.preview,{
      literal:expectedText,
      tables:material.preview_structure.tables || 0
    });
  }
  await prepareNote(vault,cases,folder,folder,"配套资料/00 配套资料.md",{literal:null,tables:0});
}

async function configureVault(vault) {
  await fs.mkdir(path.join(vault,".obsidian"),{recursive:true});
  await fs.writeFile(path.join(vault,".obsidian/app.json"),JSON.stringify({defaultViewMode:"preview",readableLineLength:true}));
}

async function until(fn, ms=30000) {
  const end = Date.now()+ms;
  let last;
  do {
    try { const value = await fn(); if (value) return value; } catch (e) { last=e; }
    await delay(250);
  } while (Date.now()<end);
  throw new Error("Timed out "+(last ? last.message : ""));
}
async function connect(url) {
  const ws = new WebSocket(url);
  await new Promise((ok,fail)=>{ws.addEventListener("open",ok,{once:true}); ws.addEventListener("error",fail,{once:true});});
  const pending=new Map();
  let seq=0;
  ws.addEventListener("message",({data})=>{
    const m=JSON.parse(data), p=pending.get(m.id);
    if(p){pending.delete(m.id); if(m.error)p.fail(new Error(m.error.message)); else p.ok(m.result);}
  });
  return {
    ws,
    async call(method,params={},timeout=14000){
      const id=++seq;
      return new Promise((ok,fail)=>{
        const timer=setTimeout(()=>{pending.delete(id); fail(new Error("No reply: "+method));},timeout);
        pending.set(id,{ok(v){clearTimeout(timer);ok(v);},fail(e){clearTimeout(timer);fail(e);}});
        ws.send(JSON.stringify({id,method,params}));
      });
    }
  };
}
async function evaluate(client, expression, timeout) {
  const ret=await client.call("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true},timeout);
  if(ret.exceptionDetails) throw new Error(ret.exceptionDetails.exception?.description || ret.exceptionDetails.text);
  return ret.result.value;
}
async function readerWorkingDirectory() {
  const codeRoot = path.resolve(__dirname, "../..");
  const workspace = path.basename(path.dirname(codeRoot)) === ".runtime" ? path.resolve(codeRoot, "../..") : codeRoot;
  const runtime = path.resolve(process.env.WORLDANALYSIS_COURSE_RUNTIME || path.join(workspace, ".runtime"));
  const relative = path.relative(workspace, runtime);
  if (!relative || relative === ".." || relative.startsWith(".." + path.sep) || path.isAbsolute(relative)) {
    throw Error("阅读临时目录须在当前项目工作区内");
  }
  const working = path.join(runtime, "ob");
  await fs.mkdir(working, {recursive:true});
  if (await fs.realpath(working) !== working) throw Error("阅读临时目录不能经过链接或挂载点");
  return working;
}

async function cleanupReaderTemp(qa, working) {
  if (path.resolve(working) !== await readerWorkingDirectory()
      || path.dirname(path.resolve(qa)) !== path.resolve(working) || !path.basename(qa).startsWith("obsidian-render-")
      || await fs.realpath(working) !== path.resolve(working) || await fs.realpath(qa) !== path.resolve(qa)) {
    throw Error("阅读临时目录的实际清理边界不符");
  }
  await fs.rm(qa, {recursive:true, force:true, maxRetries:3});
}

async function main(){
  const readerRevision = process.argv[2] === "--installed-reader-revision";
  const installed = readerRevision || process.argv[2] === "--installed";
  const companion = process.argv[2] === "--companion";
  if (installed ? ![6, 7].includes(process.argv.length) : process.argv.length !== 5 || (!companion && process.argv[2] !== "--project")) {
    throw Error("用法 --project 课程包 阅读预览目录；或 --installed/--installed-reader-revision 日常库课目录 笔记相对路径 回执文件 [正式发布回执]；或 --companion 配套候选目录 回执文件");
  }
  const folder=path.resolve(process.argv[3]);
  const preview=installed || companion ? folder : path.resolve(process.argv[4]);
  const output=installed ? path.resolve(process.argv[5]) : companion ? path.resolve(process.argv[4]) : path.join(preview,"obsidian-render.json");
  // Chromium cannot read some image paths beyond the Windows legacy limit.
  // Keep the temporary vault/profile short regardless of a worker package's depth.
  const working=await readerWorkingDirectory();
  const entry=installed ? process.argv[4].split(path.sep).join("/") : "课件/00 开始学习.md";
  if (path.posix.dirname(entry)!=="课件" || !entry.endsWith(".md")) throw Error("无效的课件路径");
  const qa=await fs.mkdtemp(path.join(working,"obsidian-render-"));
  const vault=path.join(qa,"搬移后的学习库"),roam=path.join(qa,"roaming"),local=path.join(qa,"local");
  const profile=path.join(roam,"obsidian");
  const cases=new Map();
  let publishedCompanions = {};
  let app, browser, client, passed=false;
  try {
    if (companion) await prepareCompanions(vault,cases,folder);
    else {
      const receiptPath = installed && process.argv[6] ? path.resolve(process.argv[6]) : null;
      if (!installed || receiptPath) {
        const copy = await preparePublishedCompanions(vault, folder, preview, installed ? folder : preview, receiptPath);
        publishedCompanions = copy?.proofs || {};
        if (copy?.readCompanions) await preparePublishedNotes(vault, cases, folder, publishedCompanions);
      }
      await prepareNote(vault, cases, folder, preview, entry, null, publishedCompanions, readerRevision);
    }
    await configureVault(vault);
    for(const d of [profile,local]) await fs.mkdir(d,{recursive:true});
    await fs.writeFile(path.join(profile,"obsidian.json"),JSON.stringify({vaults:{a73c12e5f03b94d6:{path:vault,ts:Date.now(),open:true}},updateDisabled:true}));
    const exeCandidates = process.env.OBSIDIAN_EXE ? [process.env.OBSIDIAN_EXE] :
      [process.env.LOCALAPPDATA, process.env.ProgramFiles].filter(Boolean)
        .map(folder => path.join(folder, "Obsidian", "Obsidian.exe"));
    let exe;
    for (const candidate of exeCandidates) {
      if (await fs.stat(candidate).then(value => value.isFile(), () => false)) {
        exe = candidate;
        break;
      }
    }
    if (!exe) throw Error("找不到 Obsidian，请用 --obsidian-exe 或 OBSIDIAN_EXE 指定位置");
    app=spawn(exe,["--user-data-dir="+profile,"--remote-debugging-port=0","--remote-debugging-address=127.0.0.1",
      "--disable-background-networking","--disable-component-update","--no-first-run","--disable-gpu",
      "--disable-background-timer-throttling","--disable-renderer-backgrounding","--disable-backgrounding-occluded-windows",
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost"],{cwd:qa,windowsHide:true,
      env:{...process.env,APPDATA:roam,LOCALAPPDATA:local,TEMP:qa,TMP:qa,TMPDIR:qa},stdio:"ignore"});
    const port=await until(async()=>Number((await fs.readFile(path.join(profile,"DevToolsActivePort"),"utf8")).split(/\r?\n/)[0]),20000);
    const url="http://127.0.0.1:"+port;
    const ver=await (await fetch(url+"/json/version")).json();
    browser=await connect(ver.webSocketDebuggerUrl);
    const page=await until(async()=>(await (await fetch(url+"/json/list")).json()).find(t=>t.type==="page" && t.url.includes("index.html")),25000);
    client=await connect(page.webSocketDebuggerUrl);
    const vaultPath=await until(()=>evaluate(client,"globalThis.app?.vault?.adapter?.getBasePath?.()"),25000);
    if(path.resolve(vaultPath)!==path.resolve(vault)) throw new Error("Unexpected test profile");
    await until(async()=>{
      const state=await evaluate(client,`(()=>{
        const buttons=[...document.querySelectorAll(".modal button")];
        const allowed=buttons.find(b=>/restricted mode|限制模式|受限模式/i.test(b.textContent) && !/turn off|disable|关闭/i.test(b.textContent));
        if(allowed)allowed.click();
        return {ready:app.workspace.layoutReady && !!app.workspace.rootSplit,
          dialog:document.querySelector(".modal")?.innerText,buttons:buttons.map(b=>b.textContent)};
      })()`);
      if(!state.ready) await fs.writeFile(path.join(qa,"startup-state.json"),JSON.stringify(state));
      return state.ready;
    },22000);
    const files=[...cases.keys()];
    await until(()=>evaluate(client,JSON.stringify(files)+".every(p=>{const f=app.vault.getAbstractFileByPath(p);return f&&app.metadataCache.getFileCache(f)})"));
    const checks=[];
    const companionReading={};
    for(const file of files){
      const noteCase=cases.get(file);
      const published=noteCase.companion?.published;
      // Portrait figures can take several scroll positions each. Scale the
      // deadline while keeping the actual walk bounded and checking every item.
      const walkBudget=Math.max(90000,30000+460*noteCase.images.length+Math.ceil(noteCase.bodyCharacters/12));
      const info=await evaluate(client,`(async()=>{
        const target=app.vault.getAbstractFileByPath(${JSON.stringify(file)});
        let leaf=app.workspace.activeLeaf || app.workspace.getMostRecentLeaf() || app.workspace.getLeaf(false);
        await leaf.openFile(target,{state:{mode:"preview"}});
        if (${installed || companion || Boolean(published)}) {
          if (leaf.view.file?.path!==target.path) throw Error("初次打开时未定位到日常库的同名教材");
          const reopened=app.workspace.getLeaf("tab");
          leaf.detach();
          leaf=reopened;
          await leaf.openFile(target,{state:{mode:"preview"}});
        }
        const state=leaf.getViewState(); state.state.mode="preview"; await leaf.setViewState(state);
        const wait=(n)=>new Promise(r=>setTimeout(r,n));
        const rendered=()=>leaf.view.containerEl.querySelector(".markdown-reading-view .markdown-preview-view");
        const companion=${JSON.stringify(noteCase.companion)};
        const renderedTitle=()=>view?.querySelector("h1")?.textContent ||
          (companion?.published && view?.querySelector(".markdown-preview-sizer :is(p,pre,table,img,ul,ol,h2,h3,h4,h5,h6)")
            ? target.basename : "");
        let view;
        for(let attempt=0;attempt<100;attempt++){
          view=rendered();
          if(renderedTitle())break;
          if(view)view.scrollTop=0;
          await wait(100);
        }
        if(!renderedTitle())throw Error("reading view did not render: "+target.path);
        const seen=new Map(), seenNames=new Set(), sections=new Set(), urls=new Set(), closedAppendices=new Set(), visibleCitations=new Set();
        const resourceImagePath=${resourceImagePath.toString()};
        const tables=new Set();
        let literalMatches=false;
        const appendices=${JSON.stringify(cases?.get(file).appendices || [])};
        const provenance=${JSON.stringify(cases?.get(file).provenance || [])};
        const expectedImages=${JSON.stringify(cases.get(file).images)};
        const expectedUrls=new Set(${JSON.stringify(noteCase.urls)});
        const metadata=app.metadataCache.getFileCache(target);
        const expectedSections=(metadata?.headings||[]).filter(heading=>heading.level===2)
          .map(heading=>heading.heading.trim());
        const collectLinks=()=>{
          for(const a of view.querySelectorAll("a[href]")){
            const href=a.getAttribute("href");
            // Obsidian can expose the decoded path, including literal percent signs.
            if(expectedUrls.has(href)){
              urls.add(href);
            }else{
              let decoded;
              try { decoded=decodeURIComponent(href); } catch { continue; }
              if(expectedUrls.has(decoded)) urls.add(decoded);
            }
          }
        };
        let expanded=0, title="", formula=false, code=false, table=false, reachedBottom=false, horizontalOverflow=false;
        let bottomRepeats=0, repeats=0; const pastMissing=[];
        const walkStarted=performance.now();
        for(let pos=0;performance.now()-walkStarted<${walkBudget};){
          view.scrollTop=pos; await wait(85);
          const expandedBefore=expanded;
          for(const node of view.querySelectorAll(".callout.is-collapsed .callout-title")){
            const text=node.querySelector(".callout-title-inner")?.textContent.trim();
            if(appendices.includes(text)) closedAppendices.add(text);
            else {node.click(); expanded++;}
          }
          if(expanded>expandedBefore)await wait(65);
          // A mounted image can still be decoding when the reading view moves past it.
          // Give visible pending images a bounded chance to finish before the next scroll.
          const bounds=view.getBoundingClientRect();
          const pendingImages=[...view.querySelectorAll("img")].filter(image=>{
            const rect=image.getBoundingClientRect();
            return (!image.complete || !image.naturalWidth) && rect.top<bounds.bottom && rect.bottom>=bounds.top;
          });
          if(pendingImages.length){
            await Promise.race([Promise.allSettled(pendingImages.map(image=>image.decode())),wait(700)]);
          }
          for(const i of view.querySelectorAll("img")){
            const src=i.getAttribute("src")||"";
            if(i.complete && i.naturalWidth>0){
              const name=decodeURIComponent(src.split("?")[0].split("/").pop());
              const imagePath=resourceImagePath(src,${JSON.stringify(vault)},target.path.split("/")[0]);
              seenNames.add(name);
              seen.set(imagePath||src,{name,path:imagePath,width:i.naturalWidth,height:i.naturalHeight,fit:i.getBoundingClientRect().width<=view.clientWidth});
            }
          }
          for(const h of view.querySelectorAll("h2")){
            sections.add(h.textContent.trim());
            if(h.dataset.heading) sections.add(h.dataset.heading.trim());
          }
          title=title||renderedTitle();
          horizontalOverflow=horizontalOverflow||view.scrollWidth>view.clientWidth+2;
          formula=formula||!!view.querySelector("mjx-container,.math-block,.MathJax");
          code=code||!!view.querySelector("pre code");
          table=table||!!view.querySelector("table");
          if(companion){
            for(const item of view.querySelectorAll("table")) tables.add(item.innerText);
            if(companion.literal!==null){
              literalMatches=literalMatches||[...view.querySelectorAll("pre code")].some(item=>
                item.textContent.replace(/\\r\\n/g,"\\n").replace(/\\n$/,"")===companion.literal);
            }
          }
          collectLinks();
          if(provenance.length){
            const visibleText=view.innerText.replace(/\\s+/g," ")
              .replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;");
            for(const citation of provenance){
              if(visibleText.includes(citation)) visibleCitations.add(citation);
            }
            for(const label of view.querySelectorAll("em,strong")){
              if(label.innerText.trim()==="对照" && label.parentElement.innerText.trim()==="对照"){
                visibleCitations.add("对照");
              }
            }
          }
          const height=view.scrollHeight;
          const atBottom=view.scrollTop+view.clientHeight>=height-3;
          const sawEnding=expectedSections.every(section=>sections.has(section)) &&
            appendices.every(appendix=>closedAppendices.has(appendix)) &&
            expectedImages.every(name=>seenNames.has(name)) &&
            (!companion || (tables.size>=companion.tables && (companion.literal===null || literalMatches)));
          // Obsidian can briefly report a smaller document before the next chunks are mounted.
          bottomRepeats=atBottom ? bottomRepeats+1 : 0;
          if(atBottom && sawEnding && bottomRepeats>=2){reachedBottom=true;break;}
          if(bottomRepeats>=4 && !sawEnding && repeats<2){
            pastMissing.push(expectedImages.filter(name=>!seenNames.has(name)).length);
            repeats++; bottomRepeats=0; pos=0; view.scrollTop=0; await wait(400); continue;
          }
          if(bottomRepeats>=20)break;
          pos=view.scrollTop+Math.max(120,view.clientHeight*0.68);
        }
        await wait(175);
        const box=view.getBoundingClientRect();
        const overflowElements=[...view.querySelectorAll("*")].filter(el=>{
          const rect=el.getBoundingClientRect();
          return rect.width>0 && rect.right>box.right+2;
        }).slice(-8).map(el=>({tag:el.tagName,cls:el.className,width:Math.round(el.getBoundingClientRect().width)}));
        const links=metadata?.links||[];
        const internal=links.map(l=>{
          const [file,mark]=l.link.split("#",2);
          const dest=file ? app.metadataCache.getFirstLinkpathDest(file,target.path) : target;
          const cache=dest && app.metadataCache.getFileCache(dest);
          const found=!!dest && (!mark || (mark.startsWith("^") ? !!cache?.blocks?.[mark.slice(1)] :
            !!cache?.headings?.some(h=>h.heading===mark)));
          return {link:l.link,found};
        });
        return {file:target.path,mode:leaf.view.getMode(),title,expanded,reopened:${installed || companion || Boolean(published)},reachedBottom,repeats,pastMissing,
          sections:[...sections],closedAppendices:[...closedAppendices],
          images:[...seen.values()],
          internal, formula, code, table, rawLinks:urls.size,
          ...(companion ? {renderedTables:tables.size,literalMatches:companion.literal===null ? null : literalMatches} : {}),
          missingRawLinks:[...expectedUrls].filter(url=>!urls.has(url)),visibleCitations:[...visibleCitations],
          horizontalOverflow:horizontalOverflow||view.scrollWidth>view.clientWidth+2,
          clientWidth:view.clientWidth, scrollWidth:view.scrollWidth,
          scrollTop:view.scrollTop,scrollHeight:view.scrollHeight,clientHeight:view.clientHeight,overflowElements};
      })()`,walkBudget+30000);
      const actualDigest=createHash("sha256").update(await fs.readFile(path.join(vault,file))).digest("hex");
      if(actualDigest!==noteCase.digest) throw Error("阅读过程中文档版本发生变化 "+file);
      info.document_sha256=actualDigest;
      if(published) companionReading[published]=info;
      else checks.push(info);
    }
    const result={version:ver.Browser,testVault:vault,checks,
      ...(Object.keys(publishedCompanions).length ? {companions: publishedCompanions} : {}),
      ...(Object.keys(companionReading).length ? {companion_reading:companionReading} : {})};
    const unreadable=[...checks,...Object.values(companionReading)].filter(v=>v.mode!=="preview" || !v.title || v.horizontalOverflow ||
      v.internal.some(l=>!l.found) || v.images.some(i=>!i.fit) || (()=>{
        const want=cases.get(v.file);
        return want.images.some(f=>!v.images.some(i=>i.name===f)) || v.missingRawLinks.length>0 ||
          want.appendices.some(title=>!v.closedAppendices.includes(title)) ||
          (!v.reachedBottom||!!v.expanded||v.visibleCitations.length>0) ||
          (want.formula&&!v.formula) || (want.code&&!v.code) || (want.table&&!v.table);
      })());
    if(unreadable.length){
      await fs.writeFile(path.join(qa,"incomplete-render.json"),JSON.stringify(result,null,2));
      throw Error(`Incomplete reading-view checks: ${unreadable.length} notes; full observations: ${path.join(qa,"incomplete-render.json")}`);
    }
    const {testVault, ...receipt} = result;
    await fs.writeFile(output, JSON.stringify(receipt,null,2)+"\n");
    passed=true;
    const rendered=[...checks,...Object.values(companionReading)];
    console.log("Rendered",rendered.length,"notes and",rendered.reduce((a,v)=>a+v.images.length,0),"images");
  }catch(error){
    // Keep the full isolated evidence, including failures before the application starts.
    const diagnostic=path.join(qa,"failure-report.json");
    const expected=[...cases.entries()].map(([file,c])=>({file,digest:c.digest,images:c.images,
      urls:c.urls,appendices:c.appendices}));
    await fs.writeFile(diagnostic,JSON.stringify({error:String(error),folder,preview,entry,expected},null,2)+"\n");
    throw Error(`${String(error.message||error).slice(0,1200)}; failure evidence: ${diagnostic}`);
  }finally{
    if(browser){try{await browser.call("Browser.close");}catch{} browser.ws.close();}
    if(client)client.ws.close();
    if(app && app.exitCode===null){await delay(1200); if(app.exitCode===null) app.kill();}
    if(passed) {
      await cleanupReaderTemp(qa, working).catch(error => console.error("阅读已通过，临时目录保留待核对:", qa, error.message));
    }
  }
}
module.exports = {readerWorkingDirectory, cleanupReaderTemp, resourceImagePath};
if (require.main === module) main().catch(e=>{console.error(e.message);process.exitCode=1;});
