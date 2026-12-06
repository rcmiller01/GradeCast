import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { DefectOverlayCanvas } from './DefectOverlayCanvas';
import type { Defect } from '../../types/nodeTypes';
import type { AnnotationPolygon } from '../../utils/annotationPolygon';
const polygon: AnnotationPolygon = [[100,100],[400,200],[300,400],[200,250],[100,400]];
beforeEach(() => {
  vi.stubGlobal('Image',class {width=1000;height=1000;complete=true;onload?:()=>void; set src(_:string){setTimeout(()=>this.onload?.(),0)}});
  vi.stubGlobal('ResizeObserver',class {observe(){} disconnect(){}});
  vi.spyOn(HTMLElement.prototype,'clientWidth','get').mockReturnValue(1000);
  vi.spyOn(HTMLCanvasElement.prototype,'getBoundingClientRect').mockReturnValue({x:0,y:0,left:0,top:0,right:1000,bottom:1000,width:1000,height:1000,toJSON(){}});
  const context=new Proxy({measureText:()=>({width:50})},{get(target,key){return key in target ? target[key as keyof typeof target] : ()=>{}}});
  vi.spyOn(HTMLCanvasElement.prototype,'getContext').mockReturnValue(context as unknown as CanvasRenderingContext2D);
});
afterEach(()=>{vi.restoreAllMocks();vi.unstubAllGlobals()});
async function ready(container:HTMLElement){const canvas=container.querySelector('canvas')!;await waitFor(()=>expect(canvas.width).toBe(1000));return canvas;}
function trace(canvas:HTMLCanvasElement, points:AnnotationPolygon){fireEvent.mouseDown(canvas,{clientX:points[0][0],clientY:points[0][1]});for(const [clientX,clientY] of points.slice(1))fireEvent.mouseMove(canvas,{clientX,clientY});fireEvent.mouseUp(canvas,{clientX:points[0][0],clientY:points[0][1]});}
it('draws a concave freehand shape and reports both outline and envelope',async()=>{
  const create=vi.fn();const {container}=render(<DefectOverlayCanvas imageUrl="/synthetic.png" defects={[]} mode="draw" drawShape="outline" onDefectCreate={create}/>);
  trace(await ready(container),polygon);
  expect(create).toHaveBeenCalledWith([100,100,400,400],polygon);
});
it('rejects crossings and cancels when leaving the image or changing modes',async()=>{
  const create=vi.fn();const props={imageUrl:'/synthetic.png',defects:[],onDefectCreate:create,drawShape:'outline' as const};
  const page=render(<DefectOverlayCanvas {...props} mode="draw"/>);const canvas=await ready(page.container);
  trace(canvas,[[100,100],[400,400],[100,400],[400,100]]);
  expect(screen.getByRole('alert')).toHaveTextContent('without crossing');expect(create).not.toHaveBeenCalled();
  fireEvent.mouseDown(canvas,{clientX:100,clientY:100});fireEvent.mouseMove(canvas,{clientX:400,clientY:100});fireEvent.mouseLeave(canvas);fireEvent.mouseUp(canvas,{clientX:300,clientY:400});
  expect(create).not.toHaveBeenCalled();
  fireEvent.mouseDown(canvas,{clientX:100,clientY:100});page.rerender(<DefectOverlayCanvas {...props} mode="select"/>);page.rerender(<DefectOverlayCanvas {...props} mode="draw"/>);fireEvent.mouseUp(canvas,{clientX:300,clientY:400});expect(create).not.toHaveBeenCalled();
});
it('retains the rectangle default for existing consumers',async()=>{
 const create=vi.fn();const {container}=render(<DefectOverlayCanvas imageUrl="/synthetic.png" defects={[]} mode="draw" onDefectCreate={create}/>);const canvas=await ready(container);
 fireEvent.mouseDown(canvas,{clientX:100,clientY:100});fireEvent.mouseMove(canvas,{clientX:400,clientY:400});fireEvent.mouseUp(canvas,{clientX:400,clientY:400});expect(create).toHaveBeenCalledWith([100,100,400,400]);
});
it('uses source pixels on high-density screens and preserves virtual annotation coordinates',async()=>{
 vi.stubGlobal('Image',class {width=3000;height=3000;naturalWidth=3000;naturalHeight=3000;complete=true;onload?:()=>void;set src(_:string){setTimeout(()=>this.onload?.(),0)}});
 vi.spyOn(window,'devicePixelRatio','get').mockReturnValue(2);
 const create=vi.fn();const {container}=render(<DefectOverlayCanvas imageUrl="/original.jpg" defects={[]} mode="draw" onDefectCreate={create}/>);
 const canvas=container.querySelector('canvas')!;
 await waitFor(()=>expect(canvas.width).toBe(2000));
 expect(canvas.height).toBe(2000);
 fireEvent.mouseDown(canvas,{clientX:100,clientY:100});fireEvent.mouseMove(canvas,{clientX:400,clientY:400});fireEvent.mouseUp(canvas,{clientX:400,clientY:400});
 expect(create).toHaveBeenCalledWith([100,100,400,400]);
});
it('selects the outline itself and lets the reviewer move a vertex',async()=>{
 const click=vi.fn(),update=vi.fn();const defect={id:'p',bbox:[100,100,400,400],polygon,type:'crease_bend',severity:'minor'} as Defect;
 const {container}=render(<DefectOverlayCanvas imageUrl="/synthetic.png" defects={[defect]} mode="select" selectedIds={new Set(['p'])} onDefectClick={click} onDefectUpdate={update}/>);const canvas=await ready(container);
 fireEvent.click(canvas,{clientX:200,clientY:390});expect(click).not.toHaveBeenCalled();fireEvent.click(canvas,{clientX:200,clientY:200});expect(click).toHaveBeenCalledWith('p');
 fireEvent.mouseDown(canvas,{clientX:100,clientY:100});fireEvent.mouseMove(canvas,{clientX:80,clientY:80});fireEvent.mouseUp(canvas,{clientX:80,clientY:80});expect(update).toHaveBeenCalledWith('p','polygon',[[80,80],...polygon.slice(1)]);
});
