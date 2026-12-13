/* Optional development-side tests; Node is not a runtime dependency of CloudOps. */
const assert = require("node:assert/strict");
const {generateArn, scopedArn, matchesOption, matchesInventory} = require("../static/ui.js");
const bucket = "arn:aws:s3:::northstar-application-logs";
assert.equal(generateArn(bucket, "fixed", "ignored"), bucket);
assert.equal(generateArn(bucket+"/*", "fixed", ""), bucket+"/*");
assert.equal(generateArn(bucket, "object", "app/startup.log"), bucket+"/app/startup.log");
assert.equal(generateArn(bucket, "object", "app/*"), bucket+"/app/*");
assert.equal(generateArn(bucket, "object", ""), "");
assert.equal(generateArn(bucket, "object", " "), "");
assert.equal(generateArn("", "fixed", ""), "");
assert.equal(generateArn("*", "fixed", ""), "*");
assert.equal(generateArn(bucket, "object", "a".repeat(1200)), "");
assert.equal(matchesInventory("Northstar-web-01", " WEB ", "EC2", "EC2"), true);
assert.equal(matchesInventory("Northstar-web-01", "web", "EC2", "S3"), false);
assert.equal(matchesInventory("Northstar-web-01", "backups", "EC2", ""), false);
assert.equal(matchesInventory("Northstar-web-01", "", "EC2", ""), true);
assert.equal(scopedArn(bucket, "bucket", "", ""), "");
assert.equal(scopedArn(bucket, "bucket", "bucket", ""), bucket);
assert.equal(scopedArn(bucket, "bucket", "all", ""), bucket+"/*");
assert.equal(scopedArn(bucket, "bucket", "object", "logs/*"), bucket+"/logs/*");
assert.equal(scopedArn(bucket, "bucket", "object", ""), "");
assert.equal(scopedArn("arn:aws:ec2:example", "fixed", "", ""), "arn:aws:ec2:example");
assert.equal(matchesOption({textContent:"Readable alias", value:"actual-technical-id"}, "technical"), true);
assert.equal(matchesOption({textContent:"Readable alias", value:"actual-technical-id"}, " ALIAS "), true);
console.log("ARN scope, inventory and canonical option assertions passed");

// Exercise the real event wiring using a tiny DOM stub; no browser dependencies.
const fs = require("node:fs");
const vm = require("node:vm");
function control(value = "") {
  return {value, dataset:{}, hidden:true, disabled:false, handlers:{},
    addEventListener(type, fn) {this.handlers[type] = fn;},
    fire(type, event) {this.handlers[type](event);},
    focus() {this.focused = true;}};
}
function assertLocalEnterIsSafe(input) {
  for (const [key, isComposing, expected] of [["Enter",false,true],["Enter",true,false],["Escape",false,false],["Tab",false,false]]) {
    let prevented=false;
    input.fire("keydown",{key,isComposing,preventDefault(){prevented=true;}});
    assert.equal(prevented,expected);
  }
}
const choice=control(), key=control(), wrap=control(), preview=control(), use=control(), input=control("manual-arn");
const arnService=control(), resourceWrap=control(), arnCount=control(), scope=control(), scopeWrap=control(), broad=control(), copy=control(), copyStatus=control();
const placeholder={value:"",dataset:{},textContent:"Select a resource"};
const s3Option={value:bucket,dataset:{kind:"bucket",service:"S3"},textContent:"Northstar logs"};
const ec2Option={value:"arn:aws:ec2:example",dataset:{kind:"fixed",service:"EC2"},textContent:"Worker"};
choice.options=[placeholder,s3Option,ec2Option];
choice.replaceChildren=(...items)=>{choice.options=items;};
Object.defineProperty(choice,"selectedOptions",{get:()=>choice.options.filter(o=>o.value===choice.value)});
const elements={"[data-arn-choice]":choice,"[data-arn-key-wrap]":wrap,"[data-arn-key]":key,"[data-arn-preview]":preview,"[data-arn-use]":use,
  "[data-arn-service]":arnService,"[data-arn-resource-wrap]":resourceWrap,"[data-arn-count]":arnCount,
  "[data-arn-scope]":scope,"[data-arn-scope-wrap]":scopeWrap,"[data-arn-broad]":broad,"[data-arn-copy]":copy,"[data-arn-copy-status]":copyStatus};
const helper={hidden:true,querySelector:s=>elements[s],closest:()=>({querySelector:()=>input})};
const search=control(), service=control(), clear=control(), count=control(), empty=control(), controls=control();
controls.querySelector=s=>({"[data-filter-search]":search,"[data-filter-service]":service,"[data-filter-clear]":clear,"[data-filter-count]":count})[s];
const rows=[{textContent:"northstar-web-01",dataset:{service:"EC2"}},{textContent:"northstar-backups",dataset:{service:"S3"}}];
const panel={querySelector:s=>s==="[data-filter-controls]"?controls:empty,querySelectorAll:()=>rows};
let submit, accept=false;
const document={getElementById:()=>null,querySelectorAll:s=>s==="[data-arn-helper]"?[helper]:s==="[data-inventory-filter]"?[panel]:[],addEventListener:(t,fn)=>{submit=fn;}};
vm.runInNewContext(fs.readFileSync(require.resolve("../static/ui.js"),"utf8"),{document,window:{confirm:()=>accept,location:{hash:""},addEventListener(){}}});
assert.equal(helper.hidden,false);
assert.equal(use.disabled,true);
assert.equal(resourceWrap.hidden,true);
arnService.value="S3"; arnService.fire("change");
assert.equal(resourceWrap.hidden,false);
assert.deepEqual(choice.options,[placeholder,s3Option]);
choice.value=bucket; choice.fire("change");
assert.equal(scopeWrap.hidden,false); assert.equal(use.disabled,true);
scope.value="object"; scope.fire("change");
assert.equal(wrap.hidden,false); assert.equal(use.disabled,true);
key.value="app/*";key.fire("input");
assertLocalEnterIsSafe(key);
assert.equal(preview.textContent,bucket+"/app/*"); assert.equal(input.value,"manual-arn");
assert.equal(arnCount.textContent,"1 resource available");
assert.equal(choice.value,bucket);assert.equal(preview.textContent,bucket+"/app/*");
use.fire("click"); assert.equal(input.value,bucket+"/app/*");
scope.value="all";scope.fire("change");assert.equal(preview.textContent,bucket+"/*");assert.equal(wrap.hidden,true);
arnService.value="EC2";arnService.fire("change");
assert.equal(scopeWrap.hidden,true);assert.equal(use.disabled,true);assert.equal(choice.options[1],ec2Option);
assert.equal(choice.value,"");assert.equal(input.value,bucket+"/app/*");
choice.value=ec2Option.value;choice.fire("change");assert.equal(preview.textContent,ec2Option.value);
arnService.value="all";arnService.fire("change");assert.equal(resourceWrap.hidden,true);assert.equal(broad.hidden,false);assert.equal(preview.textContent,"*");assert.equal(input.value,bucket+"/app/*");
arnService.value="IAM";arnService.fire("change");assert.equal(choice.disabled,true);assert.equal(use.disabled,true);
assert.equal(count.textContent,"2 of 2 shown");
search.value="backups";search.fire("input");assert.equal(rows[0].hidden,true);assert.equal(rows[1].hidden,false);
assertLocalEnterIsSafe(search);
service.value="EC2";service.fire("change");assert.equal(empty.hidden,false);
clear.fire("click");assert.equal(empty.hidden,true);assert.equal(count.textContent,"2 of 2 shown");
let prevented=false;
const event={target:{dataset:{}},submitter:{dataset:{confirm:"Delete?"}},preventDefault(){prevented=true;}};
submit(event);assert.equal(prevented,true);
prevented=false;accept=true;submit(event);assert.equal(prevented,false);
accept=false;submit({...event,submitter:{dataset:{}}});assert.equal(prevented,false);
console.log("DOM wiring, filter reset and cancel/confirm assertions passed");

// Action picker: opening/filtering does not clear checked actions.
const a=control("s3:GetObject"), b=control("s3:PutObject"), c=control("ec2:StopInstances");
const actionRows=[a,b,c].map(input=>({hidden:false,querySelector:()=>input}));
const actionSearch=control(), actionSearchWrap=control(), actionCount=control(), actionEmpty=control(), actionError=control();
const actionForm=control(); actionForm.querySelector=()=>actionError;
const actionPicker={open:false,querySelectorAll:()=>actionRows,
  querySelector:s=>({"[data-action-count]":actionCount,"[data-action-search]":actionSearch,"[data-action-empty]":actionEmpty,"[data-action-search-wrap]":actionSearchWrap})[s],
  closest:()=>actionForm};
const actionDocument={getElementById:()=>null,querySelectorAll:s=>s==="[data-action-picker]"?[actionPicker]:[],addEventListener(){}};
vm.runInNewContext(fs.readFileSync(require.resolve("../static/ui.js"),"utf8"),{document:actionDocument,window:{location:{hash:""},addEventListener(){}}});
assert.equal(actionPicker.open,false);
assert.equal(actionCount.textContent,"0 selected");
let invalid=false;
actionForm.handlers.submit({preventDefault(){invalid=true;}});
assert.equal(invalid,true); assert.equal(actionPicker.open,true); assert.equal(actionError.hidden,false);
a.checked=true;a.fire("change"); b.checked=true;b.fire("change");
assert.equal(actionCount.textContent,"2 selected");assert.equal(actionError.hidden,true);
actionSearch.value="ec2";actionSearch.fire("input");
assertLocalEnterIsSafe(actionSearch);
assert.equal(actionRows[0].hidden,true);assert.equal(actionRows[2].hidden,false);
assert.equal(a.checked,true);assert.equal(b.checked,true);
actionPicker.open=false;actionPicker.open=true;
actionSearch.value="";actionSearch.fire("input");
assert.equal(actionRows[0].hidden,false);assert.equal(actionCount.textContent,"2 selected");
invalid=false;actionForm.handlers.submit({preventDefault(){invalid=true;}});
assert.equal(invalid,false);
console.log("Action picker selection, filtering and validation assertions passed");

const iamSection={open:false,matches:s=>s==="details.iam-section"};
const jump=control(); jump.getAttribute=()=>"#visual-policy";
let hashHandler;
const jumpWindow={location:{hash:"#visual-policy"}, addEventListener:(t,fn)=>{hashHandler=fn;}};
const jumpDocument={getElementById:id=>id==="visual-policy"?iamSection:null,
  querySelectorAll:s=>s==='.network-jump a[href^="#"]'?[jump]:[],addEventListener(){}};
vm.runInNewContext(fs.readFileSync(require.resolve("../static/ui.js"),"utf8"),{document:jumpDocument,window:jumpWindow});
assert.equal(iamSection.open,true);
iamSection.open=false; jump.fire("click"); assert.equal(iamSection.open,true);
iamSection.open=false; hashHandler(); assert.equal(iamSection.open,true);
console.log("IAM disclosure navigation assertions passed");

// Native select filtering keeps the exact current option, including legacy IDs.
function element() {
  const e=control();
  e.children=[];
  e.append=(...children)=>e.children.push(...children);
  e.setAttribute=(key,value)=>e[key]=value;
  return e;
}
const nativeSelect=control("canonical-old");
nativeSelect.dataset.searchSelect="identities";
const old={value:"canonical-old",textContent:"Readable legacy alias"};
const other={value:"new-name",textContent:"New identity"};
nativeSelect.options=[old,other];
nativeSelect.replaceChildren=(...options)=>{nativeSelect.options=options;};
let inserted;
nativeSelect.closest=()=>({before:wrapper=>{inserted=wrapper;}});
const searchDocument={getElementById:()=>null,addEventListener(){},createElement:element,
  querySelectorAll:s=>s==="[data-search-select]"?[nativeSelect]:[]};
vm.runInNewContext(fs.readFileSync(require.resolve("../static/ui.js"),"utf8"),{document:searchDocument,window:{location:{hash:""},addEventListener(){}}});
const searchInput=inserted.children[0].children[0], searchStatus=inserted.children[1];
searchInput.value="new"; searchInput.fire("input");
assertLocalEnterIsSafe(searchInput);
assert.deepEqual(nativeSelect.options,[old,other]);
assert.equal(nativeSelect.value,"canonical-old");
assert.match(searchStatus.textContent,/Current selection retained/);
nativeSelect.value="new-name"; nativeSelect.fire("change");assert.deepEqual(nativeSelect.options,[other]);
searchInput.value="canonical";searchInput.fire("input");assert.deepEqual(nativeSelect.options,[old,other]);
assert.equal(nativeSelect.value,"new-name");
searchInput.value="nothing";searchInput.fire("input");assert.deepEqual(nativeSelect.options,[other]);
assert.equal(nativeSelect.value,"new-name");
console.log("Searchable selects preserve actual selected value and no-match safety; Enter is blocked on local filter and ARN preview inputs");

// An incident deep link opens all containing disclosures, not other resources.
const outer={open:false,matches:s=>s==="details",parentElement:null};
const inner={open:false,matches:s=>s==="details",parentElement:outer};
let scrolled=false;
const target={matches:s=>s===".resource-target",parentElement:inner,scrollIntoView(){scrolled=true;}};
const targetDocument={getElementById:id=>id==="resource-northstar-test@developer"?target:null,querySelectorAll:()=>[],addEventListener(){}};
vm.runInNewContext(fs.readFileSync(require.resolve("../static/ui.js"),"utf8"),{document:targetDocument,window:{location:{hash:"#resource-northstar-test%40developer"},addEventListener(){}}});
assert.equal(outer.open,true);assert.equal(inner.open,true);assert.equal(scrolled,true);
console.log("Encoded deep link opens containing disclosures");

// Clipboard success and failure are based on the actual clipboard result.
(async()=>{
 const button=control();button.dataset.copy="canonical-arn";let status,clipboardValue,fail=false;
 button.after=node=>{status=node;};
 const copyDocument={getElementById:()=>null,querySelectorAll:s=>s==="[data-copy]"?[button]:[],createElement:element,addEventListener(){}};
 vm.runInNewContext(fs.readFileSync(require.resolve("../static/ui.js"),"utf8"),
   {document:copyDocument,window:{location:{hash:""},addEventListener(){}},navigator:{clipboard:{async writeText(v){if(fail)throw Error("blocked");clipboardValue=v;}}}});
 button.fire("click");await new Promise(resolve=>setImmediate(resolve));
 assert.equal(clipboardValue,"canonical-arn");assert.equal(status.textContent,"Copied.");
 fail=true;button.fire("click");await new Promise(resolve=>setImmediate(resolve));
 assert.match(status.textContent,/Clipboard unavailable/);
 console.log("Clipboard success and failure feedback passed");
})().catch(err=>{console.error(err);process.exitCode=1;});
