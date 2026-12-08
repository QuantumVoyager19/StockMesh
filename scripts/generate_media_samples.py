import argparse
import shutil
import subprocess
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = ROOT / "data" / "media_samples"


def _font(size: int):
    candidates = (
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
    )
    for candidate in candidates:
        if candidate.is_file():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default()


def create_invoice_image(output: Path) -> None:
    image = Image.new("RGB", (1800, 1000), "white")
    draw = ImageDraw.Draw(image)
    font = _font(48)
    today = date.today()
    lines = (
        "SHREE MARKET - SYNTHETIC DEMO",
        f"INVOICE NO: DEMO-{today.strftime('%Y%m%d')}",
        f"DATE: {today.isoformat()}",
        "Amul Taaza Milk 500ml 2 pack 32.00 64.00",
        "Mother Dairy Toned Milk 500ml 3 pack 31.00 93.00",
        "TOTAL 157.00",
    )
    y = 90
    for line in lines:
        draw.text((100, y), line, fill="black", font=font)
        y += 130
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output, format="PNG", optimize=True)


def create_audio_samples(output_dir: Path) -> None:
    espeak = shutil.which("espeak-ng")
    if espeak is None:
        raise RuntimeError(
            "Audio sample generation requires espeak-ng; run it in the media container"
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    samples = (
        (
            "english_inventory.wav",
            "en-us",
            "I have twenty packs of a-mool Taaza milk.",
            105,
        ),
        (
            "hindi_inventory.wav",
            "hi",
            "मेरे पास अमूल दूध के बीस पैकेट बचे हैं",
            105,
        ),
    )
    for filename, voice, text, speed in samples:
        subprocess.run(
            [
                espeak,
                "-v",
                voice,
                "-s",
                str(speed),
                "-w",
                str(output_dir / filename),
                text,
            ],
            check=True,
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate deterministic invoice and spoken synthetic test inputs."
    )
    parser.add_argument("--output-dir", type=Path, default=SAMPLE_DIR)
    parser.add_argument(
        "--image-only",
        action="store_true",
        help="Create only the invoice image when espeak-ng is unavailable",
    )
    args = parser.parse_args()
    create_invoice_image(args.output_dir / "demo_invoice.png")
    if not args.image_only:
        create_audio_samples(args.output_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
