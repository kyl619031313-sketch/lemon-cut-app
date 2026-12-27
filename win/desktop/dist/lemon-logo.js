/* 从 前沿视频探索/prototypes/lemon_logo_motion 复制来的，只改了落位和配色，让最后一帧和 logo.svg 一样；开场只用 intro。
   柠檬标志动效组件：零依赖。<lemon-logo state="intro|idle|loading|success" hover></lemon-logo>
   坐标系：原点=上半圆圆心，u 轴沿切缝向右上，n 轴垂直切缝向右下。所有姿态都是时间的纯函数。 */
(function(){
const G={cx:392.4,cy:385.15,R:268.6,c1:21.6,c2:69.6,lu:-52.7,ln:43.5,du:327.9,dn:32.1,dr:60};
const T={intro:1.5,loop:3,success:1.15};                      // 时长（秒），想整体变快变慢改这里
const cl=(x,a=0,b=1)=>Math.min(b,Math.max(a,x)),mix=(a,b,t)=>a+(b-a)*t,pr=(t,a,b)=>cl((t-a)/(b-a));
const io=x=>x<.5?4*x*x*x:1-Math.pow(-2*x+2,3)/2,out=x=>1-Math.pow(1-x,3),inn=x=>x*x*x;
const spr=(t,f,z)=>{if(t<=0)return 0;const w=2*Math.PI*f,d=w*Math.sqrt(1-z*z);return 1-Math.exp(-z*w*t)*(Math.cos(d*t)+z*w/d*Math.sin(d*t))};
const K=40,N=160;
/* 半颗柠檬轮廓。up=true 取切线上方；tip=柠檬两头的尖 */
function half(up,c,tip,sq){
  const R=G.R,a=Math.asin(c/R),sx=1-.06*tip,x=R*Math.cos(a)*sx,P=[];
  for(let i=0;i<K;i++)P.push([mix(-x,x,i/K),c*sq]);
  for(let i=0;i<=N;i++){
    const th=up?mix(a,-Math.PI-a,i/N):mix(a,Math.PI-a,i/N),d=th-(up?-1:1)*Math.PI/2;
    const r=R*(1+tip*(.085*Math.exp(-Math.pow(d/.14,2))+.12*Math.exp(-Math.pow(d/.55,2))));
    P.push([r*Math.cos(th)*sx,r*Math.sin(th)*sq]);
  }
  return P;
}
const rest=()=>({rot:0,scale:1,tip:0,sq:1,upN:0,upA:0,c2:G.c2,lu:G.lu,ln:G.ln,loA:0,dark:1,op:1,
  dot:{u:G.du,n:G.dn,r:G.dr,vu:0,vn:0},slit:null,drops:[],check:0,ring:0});
/* ---------- 启动：整颗柠檬 → 绿点蓄力 → 一刀切过 → 分开落位 ---------- */
const S0=.56,S1=.67,S2=.715;
function dotIntro(t){
  let u=mix(-400,-440,io(pr(t,.34,S0)));
  if(t>S0)u=mix(-440,392,Math.pow(pr(t,S0,S1),1.5));
  if(t>S1)u=392-(392-G.du)*spr(t-S1-.03,1.9,.62)+0*t;
  return u;
}
function intro(t){
  const p=rest(),k=pr(t,S2,S2+.13),q=t-S2;
  p.scale=t<.5?spr(t-.02,2.6,.55):1;p.rot=-38*(1-spr(t-.02,1.9,.7));
  p.op=t<.02?0:1;
  const w=spr(q,2.6,.5),ant=io(pr(t,.36,S0))*(1-pr(t,S1,S1+.06));
  p.tip=q>0?Math.max(0,1-w):spr(t-.1,2.8,.45);p.sq=1-.055*ant;
  p.c2=mix(G.c1,G.c2,out(k));p.dark=out(k);
  const o=spr(q,2.1,.5);                                        // 分开：先冲过头再回位
  p.lu=G.lu*o;p.ln=G.ln*o+40*Math.exp(-q*8)*Math.sin(cl(q*13,0,Math.PI))*(q>0);
  p.upN=q>0?-44*Math.exp(-q*7)*Math.sin(cl(q*11,0,Math.PI)):0;
  p.upA=q>0?-4.5*Math.exp(-q*6)*Math.sin(q*13):0;p.loA=q>.02?3.5*Math.exp(-(q-.02)*6)*Math.sin((q-.02)*12):0;
  const e=1/240;p.dot.u=dotIntro(t);p.dot.vu=(dotIntro(t)-dotIntro(t-e))/e;p.dot.r=G.dr*(t<S0?cl(spr(t-.2,2.8,.5),0,1.3):1);
  if(t>S0&&q<=0)p.slit={a:-G.R-10,b:Math.min(p.dot.u-30,G.R+10),w:7,n:G.c1};
  if(q>0&&q<.55)for(const[u0,vu,vn,r,life]of[[120,620,-260,15,.48],[190,760,120,10,.42],[40,420,330,12,.5],[-60,330,-420,8,.4],[230,900,-60,7,.36]])
    if(q<life)p.drops.push({u:u0+vu*q,n:G.dn+vn*q+500*q*q,r:r*Math.sqrt(1-q/life)});
  return p;
}
/* ---------- 加载：绿点反复穿过切缝，一圈绕下、一圈绕上 ---------- */
const gap0=-365,cU=(G.du+gap0)/2,rU=(G.du-gap0)/2;
function orbit(s){                                               // s:0..2
  const low=s%2<1,x=s%1,L=2*rU,A=Math.PI*rU,d=(x-.07*Math.sin(2*Math.PI*x))*(L+A);
  if(d<L)return[G.du-d,G.dn,d/L];
  const th=Math.PI*(1-(d-L)/A);return[cU+rU*Math.cos(th),G.dn+(low?rU:-372)*Math.sin(th),-1];
}
function loading(t){
  const p=rest(),s=((t/T.loop*2)%2+2)%2,[u,n,g]=orbit(s),e=.002,b=orbit((s-e+2)%2);
  const sm=x=>{x=cl(x);return x*x*(3-2*x)},bump=g>=0?sm(g/.085)*sm((1-g)/.12):0,x=s%1;
  const after=x>.4?Math.exp(-(x-.4)*11)*Math.sin((x-.4)*24)*6:0;  // 穿过之后两半轻轻弹一下
  p.upN=-13*bump+after;p.ln=G.ln+13*bump-after;
  const dt=e*T.loop/2;p.dot={u,n,r:G.dr-9*bump-5*(g<0?Math.sin(Math.PI*cl((x-.39)/.61)):0),vu:(u-b[0])/dt*.6,vn:(n-b[1])/dt*.6};
  return p;
}
/* ---------- 完成：绿点变成对勾 ---------- */
function success(t){
  const p=rest(),a=io(pr(t,0,.14))*(1-pr(t,.14,.22)),o=spr(t-.14,2.5,.45);
  p.upN=10*a-16*Math.exp(-cl(t-.14,0,9)*6)*Math.sin(cl(t-.14,0,9)*15);p.ln=G.ln-10*a+16*Math.exp(-cl(t-.14,0,9)*6)*Math.sin(cl(t-.14,0,9)*15);
  p.dot.u=G.du+37*o;p.dot.r=G.dr*(1-.25*a)+23*o;p.check=io(pr(t,.26,.52));p.ring=pr(t,.18,.85);return p;
}
/* ---------- 悬停：h=0..1，切口张开、绿点探出 ---------- */
function hover(p,h){p.upN-=15*h;p.ln+=15*h;p.upA-=2*h;p.loA-=2*h;p.dot.u+=24*h;p.dot.r+=4*h;return p}

const NS='http://www.w3.org/2000/svg';let uid=0;
const el=(n,a,par)=>{const e=document.createElementNS(NS,n);for(const k in a)e.setAttribute(k,a[k]);if(par)par.appendChild(e);return e};
const rgb=(a,b,t)=>`rgb(${a.map((v,i)=>Math.round(mix(v,b[i],t))).join(',')})`;
const UPc=[[-253.7,[251,226,146]],[81,[235,196,92]],[264.6,[226,180,63]]],LOc=[[-60,[206,152,35]],[264.6,[186,136,19]]];
/* logo.svg 的金属渐变，换算到这里的坐标（每格 24，倒转 30 度）；c 是那半颗的圆心 */
const loc=(x,y,c)=>{const a=(x-c[0])*24,b=(y-c[1])*24;return[a*.86603-b*.5,a*.5+b*.86603]};
const hex=s=>[1,3,5].map(i=>parseInt(s.slice(i,i+2),16));
const MU={p:[...loc(8.5,5,[16.35,16.05]),...loc(20.5,20,[16.35,16.05])],c:['#FCE7A6','#F3CB5E','#FBE6A2','#DDA935'].map(hex)};
const ML={p:[...loc(10,14,[14.455,17.157]),...loc(22,29,[14.455,17.157])],c:['#DCA736','#BE8715','#D9A941','#94690F'].map(hex)},MS=[0,.36,.5,1];
const path=P=>'M'+P.map(q=>q[0].toFixed(2)+' '+q[1].toFixed(2)).join('L')+'Z';
/* 在任意 <g> 内建一颗标志（组件和宣传片共用） */
function build(g){
  const id='lm'+(++uid),df=el('defs',{},g),gu=-.247,gn=.969,v=(q)=>({x1:q[0]*gu,y1:q[0]*gn,x2:q[1]*gu,y2:q[1]*gn,gradientUnits:'userSpaceOnUse'});
  const lin=(k,m)=>{const e=el('linearGradient',{id:id+k,x1:m.p[0],y1:m.p[1],x2:m.p[2],y2:m.p[3],gradientUnits:'userSpaceOnUse'},df);return[e,m.c.map((c,i)=>el('stop',{offset:MS[i],'stop-color':rgb(c,c,0)},e))]};
  lin('a',MU);const[B,bs]=lin('b',ML),D=el('radialGradient',{id:id+'d',gradientUnits:'userSpaceOnUse'},df);
  [[0,'#A9EBCB'],[.55,'#4CC38A'],[1,'#2F9A68']].forEach(([o,c])=>el('stop',{offset:o,'stop-color':c},D));
  const r=el('g',{},g),lo=el('path',{fill:`url(#${id}b)`},r),up=el('path',{fill:`url(#${id}a)`},r),slit=el('path',{fill:'#fff'},r);
  const dr=[0,1,2,3,4].map(()=>el('circle',{fill:'#F3D57C'},r)),ring=el('circle',{fill:'none',stroke:'#4CC38A'},r);
  const dot=el('line',{stroke:`url(#${id}d)`,'stroke-linecap':'round'},r),ck=el('path',{fill:'none',stroke:'#fff','stroke-width':14,'stroke-linecap':'round','stroke-linejoin':'round',pathLength:1,'stroke-dasharray':'1 2'},r);
  const O={root:r,A:`url(#${id}a)`,B:`url(#${id}b)`,up,lo,dot,
  // 没切开时下半用上半的渐变，两半连成一整颗；切开后换成自己的深色
  tint(k){['x1','y1','x2','y2'].forEach((a,i)=>B.setAttribute(a,mix(MU.p[i],ML.p[i],k)));bs.forEach((e,i)=>e.setAttribute('stop-color',rgb(MU.c[i],ML.c[i],k)))},
  drawDot(d){const sp=Math.hypot(d.vu,d.vn),L=Math.min(sp*.02,210),R=(-2*L+Math.sqrt(4*L*L+4*Math.PI*Math.PI*d.r*d.r))/(2*Math.PI)*.35+d.r*.65;
    const x=sp?d.vu/sp:1,y=sp?d.vn/sp:0;dot.setAttribute('x1',d.u-x*(L+.01));dot.setAttribute('y1',d.n-y*L);dot.setAttribute('x2',d.u);dot.setAttribute('y2',d.n);dot.setAttribute('stroke-width',Math.max(0,2*R));dot.setAttribute('visibility',d.r<.5?'hidden':'visible');
    // 高光在左上；拖长时跟着放大
    const q=d.r*1.6+L*.6,ox=d.r*(-.3*.866+.4*.5),oy=d.r*(-.3*.5-.4*.866);D.setAttribute('cx',d.u-x*L/2+ox);D.setAttribute('cy',d.n-y*L/2+oy);D.setAttribute('r',q)},
  draw(p){
    r.setAttribute('transform',`rotate(${-30})`);r.setAttribute('opacity',p.op);
    const body=`rotate(${p.rot}) scale(${Math.max(p.scale,.001)}) `;
    up.setAttribute('d',path(half(true,G.c1,p.tip,p.sq)));up.setAttribute('transform',body+`translate(0 ${p.upN}) rotate(${p.upA})`);
    lo.setAttribute('d',path(half(false,p.c2,p.tip,p.sq)));lo.setAttribute('transform',body+`translate(${p.lu} ${p.ln}) rotate(${p.loA})`);
    O.tint(p.dark);
    // 整颗时用描边盖住两半之间的接缝
    const seam=p.dark<.01;lo.setAttribute('stroke',seam?O.B:'none');lo.setAttribute('stroke-width',seam?1.5:0);
    if(p.slit&&p.slit.b>p.slit.a){const s=p.slit;slit.setAttribute('d',`M${s.a} ${s.n}L${s.b} ${s.n-s.w/2}L${s.b} ${s.n+s.w/2}Z`);slit.setAttribute('visibility','visible')}else slit.setAttribute('visibility','hidden');
    dr.forEach((c,i)=>{const d=p.drops[i];c.setAttribute('r',d?d.r:0);if(d){c.setAttribute('cx',d.u);c.setAttribute('cy',d.n)}});
    O.drawDot(p.dot);
    const rg=p.ring;ring.setAttribute('visibility',rg>0&&rg<1?'visible':'hidden');ring.setAttribute('cx',p.dot.u);ring.setAttribute('cy',p.dot.n);ring.setAttribute('r',p.dot.r+70*out(rg));ring.setAttribute('stroke-width',12*(1-rg));ring.setAttribute('opacity',.55*(1-rg));
    ck.setAttribute('visibility',p.check>0?'visible':'hidden');ck.setAttribute('d','M-27 2L-8 21L28 -19');ck.setAttribute('transform',`translate(${p.dot.u} ${p.dot.n}) rotate(30)`);ck.setAttribute('stroke-dashoffset',1-p.check);
  }};
  return O;
}
window.Lemon={G,T,build,rest,intro,loading,success,hover,half,path,el,mix,cl,pr,io,out,inn,spr,rgb,UPc,LOc};

class LemonLogo extends HTMLElement{
  static get observedAttributes(){return['state']}
  connectedCallback(){
    if(!this.L){const s=el('svg',{viewBox:'0 0 768 768',width:'100%',height:'100%',role:'img','aria-label':this.getAttribute('label')||'柠檬标志'});s.style.overflow='visible';s.style.display='block';
      this.style.display=this.style.display||'inline-block';this.appendChild(s);this.L=build(el('g',{transform:`translate(${G.cx} ${G.cy})`},s));this.h=0;this.hv=0;this.ht=0;
      const z=this.closest('[data-lemon-hover]')||this;if(this.hasAttribute('hover')){z.addEventListener('pointerenter',()=>{this.ht=1;this.kick()});z.addEventListener('pointerleave',()=>{this.ht=0;this.kick()})}}
    this.go(this.getAttribute('state')||'idle');
  }
  disconnectedCallback(){cancelAnimationFrame(this.raf);this.raf=0}
  attributeChangedCallback(n,a,b){if(this.L&&this.isConnected)this.set(b)}
  set(s){if(this.cur==='loading'&&s!=='loading'&&!this.still())this.next=s;else this.go(s)}  // 加载中切换：等绿点回到原位再接
  play(s){if(this.getAttribute('state')===s)this.set(s);else this.setAttribute('state',s)}
  still(){return matchMedia('(prefers-reduced-motion: reduce)').matches}
  go(s){if(this.cur==='success'&&s==='loading'&&!this.still()){this.go('idle');this.next=s;return}this.back=this.cur==='success'&&s==='idle';this.cur=s;this.next=null;this.t0=performance.now();this.last=this.t0;this.kick()}
  kick(){if(!this.raf){this.last=performance.now();this.raf=requestAnimationFrame(t=>this.tick(t))}}
  tick(now){
    this.raf=0;let t=Math.max(0,(now-this.t0)/1000);const dt=Math.min(.033,Math.max(0,(now-this.last)/1000));this.last=now;
    if(this.next&&(this.still()||(this.cur==='idle'?t>.3:Math.floor(t/(T.loop/2))>Math.floor((t-dt)/(T.loop/2))))){this.go(this.next);t=0}
    if(this.still()){const p=this.cur==='success'?success(9):rest();if(this.cur==='loading')p.op=.6;this.L.draw(p);return}
    const w=2*Math.PI*3,a=w*w*(this.ht-this.h)-2*.5*w*this.hv;this.hv+=a*dt;this.h+=this.hv*dt;
    if(Math.abs(this.h-this.ht)<.001&&Math.abs(this.hv)<.01){this.h=this.ht;this.hv=0}
    let p,busy=true;
    if(this.cur==='intro'){p=t<T.intro+.6?intro(t):rest();if(t>=T.intro+.6)busy=false}
    else if(this.cur==='loading')p=loading(t);
    else if(this.cur==='success'){p=success(t);if(t>T.success+.6)busy=false}
    else{p=rest();busy=false;if(this.back&&t<.3){const k=1-io(t/.3);p.dot.u+=37*k;p.dot.r+=23*k;p.check=cl(k*2-1);busy=true}}
    if(this.cur!=='loading')hover(p,this.h);
    this.L.draw(p);if(busy||this.h!==this.ht||this.next)this.kick();
  }
}
customElements.define('lemon-logo',LemonLogo);
})();
