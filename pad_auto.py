import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from drawings import Drawing
from engine import CACHE_WRITE_30M, DEEPSEEK, DEFAULT_MODEL, RATES, ReviewNeeded, api_key, rate_id, run_agent, usage_label
from geometry import atomic_write
from pattern import positions
from precision import refine


def new_run(parent):
    parent.mkdir(parents=True,exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=datetime.now().strftime("%Y%m%d-%H%M%S-"),dir=parent))


def cli_path():
    cmd = shutil.which("kicad-cli")
    if cmd or os.name!="nt":
        return cmd
    bases = [Path(os.getenv("ProgramFiles","C:/Program Files"))/"KiCad",Path.home()/"Tools/KiCad"]
    for base in bases:
        for path in sorted(base.glob("**/bin/kicad-cli.exe"),reverse=True) if base.is_dir() else []:
            return str(path)


def save_result(run, name, data, report):
    with tempfile.TemporaryDirectory(dir=run) as tmp:
        staging = Path(tmp)/"Footprints.pretty"
        staging.mkdir()
        (staging/(name+".kicad_mod")).write_text(data,encoding="utf-8")
        cli = cli_path()
        if cli:
            svg = Path(tmp)/"render"
            svg.mkdir()
            proc = subprocess.run([cli,"fp","export","svg","-o",str(svg),str(staging)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90,
                                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            picture = svg/(name+".svg")
            if proc.returncode or not picture.is_file() or picture.stat().st_size<150:
                raise ReviewNeeded("KiCad не успя да отвори и визуализира корпуса.")
            picture.replace(run/"preview.svg")
        report["kicad_cli_rendered"] = bool(cli)
        staging.rename(run/"Footprints.pretty")
    return run/"Footprints.pretty"/(name+".kicad_mod")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pad Studio Auto — от технически PDF до KiCad")
    parser.add_argument("pdf",type=Path,help="Технически чертеж или datasheet")
    parser.add_argument("--model",choices=RATES,default=DEFAULT_MODEL,help=f"Модел на OpenAI или DeepSeek (по подразбиране {DEFAULT_MODEL})")
    parser.add_argument("--variant",default="",help="Каталожен номер или корпус за PDF с няколко варианта")
    parser.add_argument("--out",type=Path,help="Родителска папка за резултатите")
    args = parser.parse_args(argv)
    path = args.pdf.resolve()
    if not path.is_file():
        parser.exit(2,"PDF файлът не е намерен.\n")
    run = new_run(args.out or path.with_name(path.stem+"-PadAuto"))
    return run_job(path,path.name,args.variant,args.model,None,run)


def run_job(source, filename, variant, model, key, run, stop=None):
    rate = rate_id(model)
    report = {"source":filename,"model":model,"variant":variant,"status":"running",
              "pricing_usd_per_million_input_cached_output":RATES.get(rate),
              "estimated_usd":0 if rate in RATES else None,"calls":[],"inspections":[],"events":[]}
    if rate in CACHE_WRITE_30M:
        report["pricing_usd_per_million_cache_write_30m"]=CACHE_WRITE_30M[rate]
    if rate==DEEPSEEK:
        report["pricing_off_peak_usd_per_million_input_cached_output"]=report.pop("pricing_usd_per_million_input_cached_output")
        report["pricing_peak_usd_per_million_input_cached_output"]=[2*rate for rate in RATES[DEEPSEEK]]
    def checkpoint(message):
        report["progress"] = message
        report["events"].append({"time":datetime.now().strftime("%H:%M:%S"),"message":message})
        atomic_write(run/"report.json",json.dumps(report,indent=2,ensure_ascii=False))
        if stop is None and sys.stdout:
            print(message,flush=True)
        if stop is not None and stop.is_set() and report["status"]=="running":
            raise KeyboardInterrupt
    drawing = None
    try:
        checkpoint("Папка за резултата · "+str(run))
        drawing = Drawing(source)
        key = key or api_key(model)
        spec,(data,pads) = run_agent(drawing,filename,variant,model,key,report,checkpoint)
        spec,(data,pads) = refine(drawing,spec,model,key,report,checkpoint)
        checkpoint("Запис и проверка на корпуса в KiCad")
        saved = save_result(run,spec["name"],data,report)
        report.update(status="complete",footprint=str(saved.relative_to(run)),pad_count=len(pads),
                      physical_lands_and_holes=sum(1 for g in spec["groups"] for _ in positions(g)))
        checkpoint(f"Готово · {saved} · " + usage_label(report))
        return 0
    except ReviewNeeded as error:
        report.update(status="needs_review",reason=str(error))
        checkpoint("Нужна е проверка · "+str(error))
        return 2
    except (Exception,KeyboardInterrupt) as error:
        message = str(error) if not isinstance(error,KeyboardInterrupt) else "Прекратено от потребителя."
        report.update(status="cancelled" if isinstance(error,KeyboardInterrupt) else "failed",reason=message)
        checkpoint("Прекъсване · "+message)
        return 1
    finally:
        if drawing:
            drawing.doc.close()


if __name__=="__main__":
    for stream in (sys.stdout,sys.stderr):
        if stream is not None and not stream.isatty():
            stream.reconfigure(encoding="utf-8",errors="replace")
    sys.exit(main())
