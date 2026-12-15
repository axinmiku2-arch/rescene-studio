"use strict";
(() => {
 const dpr=()=>Math.min(2, window.devicePixelRatio||1);
 const clamp=(x,lo,hi)=>Math.min(hi,Math.max(lo,x));
 function program(gl,vsSource,fsSource){
  function shader(t,s){
   const sh=gl.createShader(t);gl.shaderSource(sh,s);gl.compileShader(sh);
   if(!gl.getShaderParameter(sh,gl.COMPILE_STATUS)){gl.deleteShader(sh);throw Error("预览着色器无法在此设备编译");}
   return sh;
  }
  const v=shader(gl.VERTEX_SHADER,vsSource),f=shader(gl.FRAGMENT_SHADER,fsSource),p=gl.createProgram();
  gl.attachShader(p,v);gl.attachShader(p,f);gl.linkProgram(p);gl.deleteShader(v);gl.deleteShader(f);
  if(!gl.getProgramParameter(p,gl.LINK_STATUS)){gl.deleteProgram(p);throw Error("预览图形程序无法连接");}return p;
 }
 function canvasFor(parent,label,version,report){
  const c=document.createElement("canvas");c.tabIndex=0;c.setAttribute("aria-label",label+"；方向键旋转，加减键缩放，Home 回正。");parent.append(c);
  const gl=c.getContext(version,{antialias:false,alpha:false,depth:false,premultipliedAlpha:false,preserveDrawingBuffer:false});
  if(!gl){c.remove();throw Error("此浏览器未启用 "+version+"，无法交互查看。");}
  c.addEventListener("webglcontextlost",e=>{e.preventDefault();if(c.isConnected)report(Error("预览图形设备已断开，请重新打开此标签。"));});
  return [c,gl];
 }
 function bind(c,handlers){
  let resize, frame=0, drag=null, disposed=false;
  const schedule=()=>{if(disposed||frame)return;frame=requestAnimationFrame(()=>{frame=0;if(disposed)return;const size=c.getBoundingClientRect();const w=Math.min(2200,Math.max(1,Math.round(size.width*dpr()))),h=Math.min(1500,Math.max(1,Math.round(size.height*dpr())));if(c.width!==w||c.height!==h){c.width=w;c.height=h;}handlers.draw();});};
  const point=e=>[e.clientX,e.clientY];
  c.addEventListener("pointerdown",e=>{if(!e.isPrimary||e.button!==0)return;drag={id:e.pointerId,point:point(e)};c.setPointerCapture(e.pointerId);});
  c.addEventListener("pointermove",e=>{if(!drag||drag.id!==e.pointerId)return;const [x,y]=point(e);handlers.rotate(x-drag.point[0],y-drag.point[1]);drag.point=[x,y];schedule();});
  for(const t of ["pointerup","pointercancel","lostpointercapture"])c.addEventListener(t,e=>{if(drag?.id===e.pointerId)drag=null;});
  c.addEventListener("wheel",e=>{e.preventDefault();handlers.zoom(e.deltaY>0?1:-1);schedule();},{passive:false});
  c.addEventListener("keydown",e=>{
   let done=true;switch(e.key){
    case "ArrowLeft":handlers.rotate(-15,0);break;case "ArrowRight":handlers.rotate(15,0);break;
    case "ArrowUp":handlers.rotate(0,-15);break;case "ArrowDown":handlers.rotate(0,15);break;
    case "+":case "=":handlers.zoom(-1);break;case "-":handlers.zoom(1);break;case "Home":handlers.reset();break;default:done=false;
   }if(done){e.preventDefault();schedule();}
  });
  if(window.ResizeObserver){resize=new ResizeObserver(schedule);resize.observe(c);}
  return {schedule,reset:()=>{handlers.reset();schedule();},dispose:()=>{if(disposed)return;disposed=true;resize?.disconnect();if(frame)cancelAnimationFrame(frame);c.remove();handlers.dispose?.();}};
 }
 const panoramaVS="attribute vec2 xy; varying vec2 q; void main(){q=xy;gl_Position=vec4(xy,0.,1.);}";
 const panoramaFS=[
 "precision highp float; uniform sampler2D photo; uniform vec3 props; uniform vec2 angles; varying vec2 q;",
 "const float PI=3.141592653589793;",
 "void main(){vec3 r=normalize(vec3(q.x*props.x*props.y,q.y*props.y,1.));",
 "float a=angles.x, b=angles.y; r=vec3(r.x,cos(b)*r.y+sin(b)*r.z,-sin(b)*r.y+cos(b)*r.z);",
 "r=vec3(cos(a)*r.x+sin(a)*r.z,r.y,-sin(a)*r.x+cos(a)*r.z);",
 "float theta=atan(r.x,r.z); float x=theta/props.z+.5; float y=asin(clamp(r.y,-1.,1.))/PI+.5;",
 "if(props.z>6.)x=fract(x); if(x<0.||x>1.){gl_FragColor=vec4(.04,.06,.08,1.);return;}",
 "gl_FragColor=texture2D(photo,vec2(x,clamp(y,.00001,.99999)));}"
 ].join("\n");
 function panorama(parent,url,opt,report){
  const [c,gl]=canvasFor(parent,"球面全景预览","webgl",report), p=program(gl,panoramaVS,panoramaFS),
   v=gl.createBuffer(),t=gl.createTexture(),i=new Image();
  const coverage=opt.coverage===180?Math.PI:2*Math.PI;
  let yaw=0,pitch=0,fov=70,ready=false;
  gl.useProgram(p);gl.bindBuffer(gl.ARRAY_BUFFER,v);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,3,-1,-1,3]),gl.STATIC_DRAW);
  const xi=gl.getAttribLocation(p,"xy"),ap=gl.getUniformLocation(p,"angles"),pp=gl.getUniformLocation(p,"props");
  gl.vertexAttribPointer(xi,2,gl.FLOAT,false,0,0);gl.enableVertexAttribArray(xi);
  const b=bind(c,{
   rotate(dx,dy){
    yaw-=dx*.005;pitch=clamp(pitch+dy*.005,-1.56,1.56);
    if(coverage<4)yaw=clamp(yaw,-1.55,1.55);else yaw=(yaw+Math.PI*3)%(Math.PI*2)-Math.PI;
   },zoom(s){fov=clamp(fov+s*7,26,105);},reset(){yaw=0;pitch=0;fov=70;},
   draw(){
    gl.viewport(0,0,c.width,c.height);gl.clearColor(.035,.05,.07,1);gl.clear(gl.COLOR_BUFFER_BIT);
    if(!ready)return;
    gl.useProgram(p);gl.uniform2f(ap,yaw,pitch);gl.uniform3f(pp,c.width/c.height,Math.tan(fov*Math.PI/360),coverage);gl.drawArrays(gl.TRIANGLES,0,3);
   },dispose(){i.onload=null;i.onerror=null;gl.deleteTexture(t);gl.deleteBuffer(v);gl.deleteProgram(p);}
  });
  i.onload=()=>{
   if(!c.isConnected)return;
   try{
    const max=gl.getParameter(gl.MAX_TEXTURE_SIZE);let src=i;
    if(i.naturalWidth>max||i.naturalHeight>max){
     const ratio=Math.min(max/i.naturalWidth,max/i.naturalHeight);const small=document.createElement("canvas");
     small.width=Math.floor(i.naturalWidth*ratio);small.height=Math.floor(i.naturalHeight*ratio);small.getContext("2d").drawImage(i,0,0,small.width,small.height);src=small;
    }
    gl.bindTexture(gl.TEXTURE_2D,t);gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,true);
    gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,src);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,gl.LINEAR);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MAG_FILTER,gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
    if(gl.getError()!==gl.NO_ERROR)throw Error("全景纹理超出本机预览限制");
    ready=true;b.schedule();
   }catch(e){report(e);}
  };
  i.onerror=()=>{if(c.isConnected)report(Error("全景图片无法读取"));};i.src=url;b.schedule();return b;
 }
 const gaussianVS=[
 "#version 300 es","precision highp float;",
 "layout(location=0) in vec2 quad; layout(location=1) in vec3 point; layout(location=2) in vec3 radius;",
 "layout(location=3) in vec4 quat; layout(location=4) in vec4 rgba;",
 "uniform vec3 eye; uniform mat3 basis; uniform vec2 size; out vec2 local; out vec4 col;",
 "vec3 rotateq(vec3 a,vec4 q){vec3 t=2.*cross(q.yzw,a);return a+q.x*t+cross(q.yzw,t);}",
 "vec2 shift(vec3 axis,vec3 p,float focal){return focal*(axis.xy/p.z-p.xy*axis.z/(p.z*p.z));}",
 "void main(){vec3 p=basis*(point-eye); local=quad*3.;col=rgba;",
 "if(p.z<.045||p.z>100.){gl_Position=vec4(4.,4.,1.,1.);return;}",
 "float focal=.85*size.y;vec4 q=normalize(quat);vec3 r=clamp(radius,vec3(.000001),vec3(4.));",
 "vec2 x=shift(basis*rotateq(vec3(r.x,0,0),q),p,focal),y=shift(basis*rotateq(vec3(0,r.y,0),q),p,focal),z=shift(basis*rotateq(vec3(0,0,r.z),q),p,focal);",
 "float a=x.x*x.x+y.x*y.x+z.x*z.x+.25, b=x.x*x.y+y.x*y.y+z.x*z.y, d=x.y*x.y+y.y*y.y+z.y*z.y+.25;",
 "float g=sqrt((a-d)*(a-d)*.25+b*b),e1=(a+d)*.5+g,e2=max(.25,(a+d)*.5-g);",
 "vec2 axis=abs(b)<.00001?(a>d?vec2(1.,0.):vec2(0.,1.)):normalize(vec2(b,e1-a));",
 "vec2 disp=clamp(sqrt(e1),.5,size.y)*axis*local.x+clamp(sqrt(e2),.5,size.y)*vec2(-axis.y,axis.x)*local.y;",
 "vec2 pixel=focal*p.xy/p.z+disp;gl_Position=vec4(pixel*2./size,.02,1.);}"
 ].join("\n");
 const gaussianFS=[
 "#version 300 es","precision highp float;",
 "in vec2 local; in vec4 col; out vec4 outColor;",
 "void main(){float r2=dot(local,local);if(r2>9.)discard;float alpha=exp(-.5*r2)*clamp(col.a,0.,.995);if(alpha<.004)discard;outColor=vec4(clamp(col.rgb,0.,1.),alpha);}"
 ].join("\n");
 function parseRGS(buffer){
  const header=new Uint8Array(buffer,0,Math.min(buffer.byteLength,8));
  const metric=header[4]===50,offset=metric?64:12;
  const expected=[82,83,71,83,metric?50:49,0,0,0];
  if(buffer.byteLength<offset||!expected.every((x,k)=>header[k]===x))throw Error("高斯头信息不完整");
  const view=new DataView(buffer),n=view.getUint32(8,true);
  if(!n||n>(metric?96000:250000)||buffer.byteLength!==offset+n*56)throw Error("高斯预览文件长度或点数不匹配");
  const samples=new Float32Array(buffer,offset,n*14);
  const h=metric?Array.from(new Float32Array(buffer,12,12)):[];
  if(metric&&(view.getUint32(60,true)!==1||h.some(x=>!Number.isFinite(x)||Math.abs(x)>100)||
      Math.abs(h[10])>.001||Math.abs(Math.hypot(...h.slice(9))-1)>.0011||
      [0,1,2].some(k=>h[k]>h[k+3])))throw Error("不支持的空间坐标或初始方向");
  const min=[Infinity,Infinity,Infinity],max=[-Infinity,-Infinity,-Infinity];
  for(let i=0;i<n;i++){
   const o=i*14;for(let k=0;k<14;k++)if(!Number.isFinite(samples[o+k]))throw Error("高斯预览包含无效数值");
   const q=Math.hypot(samples[o+6],samples[o+7],samples[o+8],samples[o+9]);
   if(q<.0001||metric&&Math.abs(q-1)>.011)throw Error("高斯预览包含无效朝向");
   if(metric){
    for(let k=0;k<3;k++){
      const x=samples[o+k];min[k]=Math.min(min[k],x);max[k]=Math.max(max[k],x);
      if(samples[o+k+3]<.000049||samples[o+k+3]>.200001||samples[o+k+10]<0||samples[o+k+10]>1)throw Error("无效半径或颜色");
    }
    if(samples[o+13]<.004999||samples[o+13]>1)throw Error("无效透明度");
   }
  }
  if(metric&&[0,1,2].some(k=>Math.abs(min[k]-h[k])>.0003||Math.abs(max[k]-h[k+3])>.0003))throw Error("高斯范围不一致");
  return {samples,metric,origin:metric?h.slice(6,9):[0,0,0],heading:metric?Math.atan2(h[9],h[11]):.27};
 }
 function gaussian(parent,url,_options,report){
  const [c,gl]=canvasFor(parent,"精简高斯模型预览","webgl2",report), p=program(gl,gaussianVS,gaussianFS);
  const quad=gl.createBuffer(),buf=gl.createBuffer(),vao=gl.createVertexArray(),controller=new AbortController();
  let layout=null,center=[0,0,0];
  const histogram=new Uint32Array(4096);
  let yaw=.27,pitch=.12,distance=2.7,n=0,samples=null,sorted=null,order=null,depth=null,dirty=true;
  const eyeU=gl.getUniformLocation(p,"eye"),basisU=gl.getUniformLocation(p,"basis"),sizeU=gl.getUniformLocation(p,"size");
  gl.bindVertexArray(vao);gl.bindBuffer(gl.ARRAY_BUFFER,quad);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([-1,-1,1,-1,-1,1,-1,1,1,-1,1,1]),gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);gl.vertexAttribPointer(0,2,gl.FLOAT,false,0,0);
  gl.bindBuffer(gl.ARRAY_BUFFER,buf);
  for(const [ix,sz,offset] of [[1,3,0],[2,3,12],[3,4,24],[4,4,40]]){
   gl.enableVertexAttribArray(ix);gl.vertexAttribPointer(ix,sz,gl.FLOAT,false,56,offset);gl.vertexAttribDivisor(ix,1);
  }
  gl.enable(gl.BLEND);gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);
  const b=bind(c,{
   rotate(dx,dy){yaw-=dx*.006;pitch=clamp(pitch+dy*.006,-1.54,1.54);dirty=true;},
   zoom(s){distance=clamp(distance*Math.exp(s*.12),.16,15);},
   reset(){yaw=.27;pitch=.12;distance=2.7;dirty=true;},
   draw(){
    gl.viewport(0,0,c.width,c.height);gl.clearColor(.04,.06,.085,1);gl.clear(gl.COLOR_BUFFER_BIT);
    if(!samples)return;
    const sy=Math.sin(yaw),cy=Math.cos(yaw),sp=Math.sin(pitch),cp=Math.cos(pitch);
    const fw=[sy*cp,-sp,cy*cp],right=[cy,0,-sy],up=[sy*sp,cp,cy*sp];
    // Row vectors above are transposed into WebGL's column-major matrix.
    if(dirty){
     for(let i=0;i<n;i++)depth[i]=fw[0]*samples[i*14]+fw[1]*samples[i*14+1]+fw[2]*samples[i*14+2];
     let lo=Infinity,hi=-Infinity;
     for(let i=0;i<n;i++){lo=Math.min(lo,depth[i]);hi=Math.max(hi,depth[i]);}
     histogram.fill(0);const gain=4095/Math.max(hi-lo,1e-5);
     for(let i=0;i<n;i++){depth[i]=clamp(Math.floor((hi-depth[i])*gain),0,4095);histogram[depth[i]]++;}
     let start=0;for(let i=0;i<4096;i++){const count=histogram[i];histogram[i]=start;start+=count;}
     for(let i=0;i<n;i++)order[histogram[depth[i]]++]=i;
     for(let k=0;k<n;k++){const s=order[k]*14;for(let j=0;j<14;j++)sorted[k*14+j]=samples[s+j];}
     gl.bindBuffer(gl.ARRAY_BUFFER,buf);gl.bufferData(gl.ARRAY_BUFFER,sorted,gl.DYNAMIC_DRAW);dirty=false;
    }
    gl.useProgram(p);gl.bindVertexArray(vao);
    gl.uniform3f(eyeU,center[0]-fw[0]*distance,center[1]-fw[1]*distance,center[2]-fw[2]*distance);
    gl.uniformMatrix3fv(basisU,false,[right[0],up[0],fw[0],right[1],up[1],fw[1],right[2],up[2],fw[2]]);gl.uniform2f(sizeU,c.width,c.height);
    gl.drawArraysInstanced(gl.TRIANGLES,0,6,n);
   },dispose(){controller.abort();gl.deleteVertexArray(vao);gl.deleteBuffer(quad);gl.deleteBuffer(buf);gl.deleteProgram(p);}
  });
  fetch(url,{cache:"no-store",credentials:"same-origin",signal:controller.signal}).then(r=>{
   if(!r.ok)throw Error("高斯预览文件无法读取 ("+r.status+")");
   if(Number(r.headers.get("Content-Length"))>15000000)throw Error("高斯预览超过浏览器大小限制");
   return r.arrayBuffer();
  }).then(data=>{
   if(!c.isConnected)return;
   samples=parseRGS(data);n=samples.length/14;sorted=new Float32Array(samples.length);depth=new Float32Array(n);order=new Uint32Array(n);for(let i=0;i<n;i++)order[i]=i;c.dataset.splats=String(n);b.schedule();
  }).catch(e=>{if(e.name!=="AbortError"&&c.isConnected)report(e);});
  b.schedule();return b;
 }
 window.ReSceneMediaViewers=Object.freeze({panorama,gaussian});
})();
