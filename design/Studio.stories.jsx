import React,{useState} from 'react'
import {Button} from './button'
import {NumberTicker} from './number-ticker'
import {Switch} from 'radix-ui'
import {motion,useReducedMotion} from 'motion/react'
import {Toaster,toast} from 'sonner'
import {PencilRuler,Info,Check} from 'lucide-react'
import {useFloating,autoUpdate,flip,shift,offset,useClick,useDismiss,useInteractions} from '@floating-ui/react'
import './compiled.css'
function Studio({initial=false}){
 const [on,toggle]=useState(initial),[open,change]=useState(false)
 const reduce=useReducedMotion()
 const {refs,floatingStyles,context}=useFloating({open,onOpenChange:change,whileElementsMounted:autoUpdate,middleware:[offset(8),flip(),shift({padding:12})]})
 const {getReferenceProps,getFloatingProps}=useInteractions([useClick(context),useDismiss(context)])
 return <main dir="rtl" lang="ar" className="mx-auto mt-4 max-w-sm rounded-3xl bg-slate-950 p-5 text-white">
 <Toaster dir="rtl" position="bottom-center"/>
 <div className="flex items-center gap-3"><PencilRuler aria-hidden/><h1 className="grow font-bold">تصميم الواجهات</h1>
 <button className="p-3" aria-label="المساعدة" ref={refs.setReference} {...getReferenceProps()}><Info/></button></div>
 {open&&<div ref={refs.setFloating} style={floatingStyles} {...getFloatingProps()} className="z-10 max-w-52 rounded-xl bg-white p-3 text-slate-900 shadow-xl">التفعيل للمحادثة الحالية فقط</div>}
 <div className="my-5 flex items-center justify-between"><span>تفعيل التصميم</span>
 <Switch.Root aria-label="تفعيل التصميم" checked={on} onCheckedChange={toggle} dir="ltr" className="w-14 rounded-full bg-slate-600 p-1 data-[state=checked]:bg-teal-600"><Switch.Thumb className="block size-6 rounded-full bg-white transition-transform data-[state=checked]:translate-x-6"/></Switch.Root></div>
 {on&&<motion.p initial={reduce?false:{opacity:0,y:4}} animate={{opacity:1,y:0}} className="mb-4 text-teal-200">{reduce?15:<NumberTicker className="text-teal-200" value={15}/>} أداة للتصميم والاختبار</motion.p>}
 <Button className="h-12 w-full bg-teal-300 text-slate-950 hover:bg-teal-200" onClick={()=>toast.success('تم حفظ المعاينة')}><Check/>حفظ المعاينة</Button>
 </main>
}
export default {title:'Studio',component:Studio}
export const Default={args:{initial:false}}
export const Active={args:{initial:true}}
