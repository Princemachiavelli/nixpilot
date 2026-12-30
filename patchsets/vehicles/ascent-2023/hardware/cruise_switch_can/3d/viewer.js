// Browser viewer for the board. make_viewer.py puts this file, the model and the part data in one HTML file.
import * as THREE from 'three';
import {OrbitControls} from 'three/examples/jsm/controls/OrbitControls.js';
import {GLTFLoader} from 'three/examples/jsm/loaders/GLTFLoader.js';
import {mergeGeometries} from 'three/examples/jsm/utils/BufferGeometryUtils.js';
const PARTS=window.PARTS, $=id=>document.getElementById(id);
const opt=new URLSearchParams(location.hash.slice(1));
const scene=new THREE.Scene(), cam=new THREE.PerspectiveCamera(32,1,0.5,2000), r=new THREE.WebGLRenderer({antialias:true,alpha:true,preserveDrawingBuffer:true});
r.setPixelRatio(Math.min(devicePixelRatio,2)); $('view').appendChild(r.domElement);
scene.add(new THREE.HemisphereLight(0xffffff,0x8890a0,1.7));
const key=new THREE.DirectionalLight(0xffffff,1.9); key.position.set(-40,90,30); scene.add(key);
const head=new THREE.DirectionalLight(0xffffff,0.9); cam.add(head); head.position.set(0.3,0.2,1); scene.add(cam);
const ctl=new OrbitControls(cam,r.domElement); let dirty=true; ctl.addEventListener('change',()=>dirty=true);
const parts={}; let sel=null, mode=opt.get('labels')||'main';
const lin=(r,g,b)=>new THREE.Color().setRGB(r,g,b);
function fix(m,name){ // the exporter marks plastic as metal, and black plastic has no contrast
  const o=new THREE.MeshStandardMaterial({color:m.color.clone(),side:THREE.DoubleSide}); const c=m.color, l=Math.max(c.r,c.g,c.b), s=l-Math.min(c.r,c.g,c.b);
  o.metalness=0; o.roughness=0.7;
  if(/copper|via/.test(name)) o.color=lin(0.75,0.45,0.10); else if(/_pad/.test(name)) o.color=lin(0.72,0.72,0.70);
  else if(/silkscreen/.test(name)) o.color=lin(1,1,1);
  else if(/soldermask/.test(name)){o.color=lin(0.015,0.17,0.075);o.transparent=true;o.opacity=0.82;o.depthWrite=false}
  else if(/PCB/.test(name)) o.color=lin(0.40,0.36,0.18);
  else if(/^J[12]$/.test(name)) o.color=l<0.1?lin(0.12,0.135,0.17):lin(0.85,0.58,0.15);
  else if(l<0.06&&s<0.02) o.color=lin(0.055,0.058,0.066);
  else if(l<0.2&&s>0.04) o.color=lin(0.36,0.19,0.10);
  return o; }
const b=Uint8Array.from(atob($('glb').textContent.trim()),c=>c.charCodeAt(0)); $('glb').remove();
new Response(new Blob([b]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer().then(buf=>new GLTFLoader().parse(buf,'',g=>{ try{
  g.scene.updateMatrixWorld(true); const root=g.scene.children.length===1?g.scene.children[0]:g.scene; const world=new THREE.Group(); world.scale.setScalar(1000); scene.add(world);
  for(const n of root.children){ const by=new Map(); let nm=n.name; n.traverse(o=>{ if(o.isMesh){ if(!PARTS[n.name]) nm=(o.parent.name+' '+o.name+' '+n.name); const k=o.material.uuid; if(!by.has(k)) by.set(k,{m:o.material,g:[]}); let q=new THREE.BufferGeometry(); for(const a of ['position','normal']) if(o.geometry.attributes[a]) q.setAttribute(a,o.geometry.attributes[a].clone()); q.setIndex(o.geometry.index); q=q.index?q.toNonIndexed():q; q.applyMatrix4(o.matrixWorld); if(!q.attributes.normal) q.computeVertexNormals(); by.get(k).g.push(q);} });
    const grp=new THREE.Group(); grp.name=n.name;
    for(const {m,g:gs} of by.values()){ const G=mergeGeometries(gs); const me=new THREE.Mesh(G,fix(m,PARTS[n.name]?n.name:nm)); me.userData.ref=PARTS[n.name]?n.name:null; if(me.material.transparent) me.renderOrder=1; grp.add(me);
      if(PARTS[n.name]){ const c=me.material.color, l=Math.max(c.r,c.g,c.b); const e=new THREE.LineSegments(new THREE.EdgesGeometry(G,28),new THREE.LineBasicMaterial({color:l<0.25?(/^J/.test(n.name)?0xaeb6c4:0x7c828e):0x4a4a4a,transparent:true,opacity:l<0.25?0.9:0.35})); grp.add(e);} }
    world.add(grp); if(PARTS[n.name]) parts[n.name]=grp; }
  const box=new THREE.Box3().setFromObject(world), c=box.getCenter(new THREE.Vector3()); world.position.sub(c); world.updateMatrixWorld(true);
  for(const [ref,o] of Object.entries(parts)){ const q=new THREE.Box3().setFromObject(o); const p=q.getCenter(new THREE.Vector3()); p.y=q.max.y+0.15; const d=document.createElement('div'); d.className='lb'+(PARTS[ref].main?' main':''); d.innerHTML=PARTS[ref].main?'<b>'+ref+'</b> '+PARTS[ref].short:'<b>'+ref+'</b>'; d.onclick=()=>pick(ref); $('labels').appendChild(d); o.userData={p,d,q}; }
  const v={top:[0,1,0.001],iso:[-0.45,0.95,0.9],j2:[-0.9,0.6,0.7]}[opt.get('view')||'iso']; const dist=+opt.get('dist')||105; cam.position.set(...v).normalize().multiplyScalar(dist); ctl.update();
  if(opt.get('sel')) pick(opt.get('sel')); $('load').remove(); window.READY=Object.keys(parts).length; $('n').textContent=window.READY+' parts'; dirty=true;
 }catch(e){$('load').textContent='Error: '+e.message+' '+e.stack} },e=>{$('load').textContent='Error: '+e.message})).catch(e=>{$('load').textContent='Error: '+e.message});
function pick(ref){ if(sel) parts[sel]?.traverse(o=>{if(o.isMesh)o.material.emissive.set(0)}); sel=parts[ref]?ref:null; const i=$('info'); if(!sel){i.style.display='none';dirty=true;return}
  parts[sel].traverse(o=>{if(o.isMesh)o.material.emissive.setRGB(0.25,0.13,0)}); const p=PARTS[sel]; i.style.display='block'; i.innerHTML=''; const add=(t,x)=>{const e=document.createElement(t);e.textContent=x;i.appendChild(e)}; add('h3',sel+'  '+p.value); if(p.mfr) add('div','Part: '+p.mfr); if(p.lcsc) add('div','JLCPCB: '+p.lcsc); if(p.pkg) add('div','Package: '+p.pkg); if(p.note) add('div',p.note); if(p.nets) add('small','Nets: '+p.nets); dirty=true; }
const ray=new THREE.Raycaster(); let down; r.domElement.addEventListener('pointerdown',e=>down=[e.clientX,e.clientY]);
r.domElement.addEventListener('pointerup',e=>{ if(!down||Math.hypot(e.clientX-down[0],e.clientY-down[1])>4) return; const w=r.domElement.getBoundingClientRect(); ray.setFromCamera(new THREE.Vector2((e.clientX-w.left)/w.width*2-1,1-(e.clientY-w.top)/w.height*2),cam); const h=ray.intersectObjects(scene.children,true).find(x=>x.object.isMesh); pick(h?.object.userData.ref); });
for(const q of document.querySelectorAll('input[name=l]')){ q.checked=q.value===mode; q.onchange=()=>{mode=q.value;dirty=true}; }
$('find').oninput=e=>{ const t=e.target.value.trim().toUpperCase(); if(!t) return pick(null); const k=Object.keys(parts); pick(k.find(x=>x===t)||k.find(x=>[PARTS[x].value,PARTS[x].mfr,PARTS[x].lcsc].some(y=>y&&y.toUpperCase().includes(t)))); };
$('top').onclick=()=>{const d=cam.position.length();ctl.target.set(0,0,0);cam.position.set(0,d,0.01);ctl.update()};
$('iso').onclick=()=>{ctl.target.set(0,0,0);cam.position.set(-0.45,0.95,0.9).normalize().multiplyScalar(105);ctl.update()};
function size(){ const w=innerWidth,h=innerHeight; r.setSize(w,h); cam.aspect=w/h; cam.updateProjectionMatrix(); dirty=true; } addEventListener('resize',size); size();
const V=new THREE.Vector3();
function draw(){ requestAnimationFrame(draw); if(!dirty) return; dirty=false; r.render(scene,cam); const w=innerWidth,h=innerHeight, used=[];
  const L=Object.entries(parts).filter(([,o])=>o.userData.d).map(([ref,o])=>{V.copy(o.userData.p).project(cam);return {ref,d:o.userData.d,x:(V.x+1)*w/2,y:(1-V.y)*h/2,z:V.z}}).sort((a,b)=>(b.ref===sel)-(a.ref===sel)||(PARTS[b.ref].main-PARTS[a.ref].main)||a.z-b.z);
  for(const l of L){ const on=(l.ref===sel)||(cam.position.y>0&&l.z<1&&(mode==='all'||(mode==='main'&&PARTS[l.ref].main))); let show=on; if(on){ l.d.style.display='block'; const W=l.d.offsetWidth/2+1,H=l.d.offsetHeight/2+1; const a=[l.x-W,l.y-H,l.x+W,l.y+H]; if(used.some(u=>a[0]<u[2]&&a[2]>u[0]&&a[1]<u[3]&&a[3]>u[1])) show=false; else used.push(a); } l.d.style.display=show?'block':'none'; l.d.classList.toggle('sel',l.ref===sel); l.d.style.transform='translate(-50%,-50%) translate('+l.x+'px,'+l.y+'px)'; } }
draw();
