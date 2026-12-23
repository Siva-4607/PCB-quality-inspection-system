"""Local PCB detection using the trained YOLO model."""
import base64
from io import BytesIO
from math import isfinite
from pathlib import Path
from threading import Lock

from PIL import Image, ImageDraw, UnidentifiedImageError

MODEL_PATH = (
    Path.home()
    / "Downloads"
    / "pcb inspection demo.v2i.yolov8"
    / "pcb_yolov8n.pt"
)
MODEL_IMAGE_SIZE = 640
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 12_000_000
IMAGE_CONTENT_TYPES = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}


def decode_image(data, content_type):
    if not data:
        raise ValueError("Choose an image to inspect")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Image exceeds the 8 MB upload limit")
    expected_format = IMAGE_CONTENT_TYPES.get(content_type)
    if not expected_format:
        raise ValueError("Use a JPEG, PNG, or WebP image")

    try:
        with Image.open(BytesIO(data)) as image:
            if image.format != expected_format:
                raise ValueError("Image content does not match its file type")
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise ValueError("Image dimensions exceed the inspection limit")
            image.load()
            return image.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("The uploaded image could not be decoded") from exc


def format_prediction(result):
    boxes = getattr(result, "boxes", None)
    if boxes is None:
        raise RuntimeError("The loaded model did not return object detections")

    classes = boxes.cls.tolist() if hasattr(boxes.cls, "tolist") else list(boxes.cls)
    confidences = boxes.conf.tolist() if hasattr(boxes.conf, "tolist") else list(boxes.conf)
    coordinates = boxes.xyxy.tolist() if hasattr(boxes.xyxy, "tolist") else list(boxes.xyxy)
    if not (len(classes) == len(confidences) == len(coordinates)):
        raise RuntimeError("The model returned inconsistent detection data")

    names = result.names
    detections = []
    for class_id, confidence, coordinate in zip(classes, confidences, coordinates):
        class_id = int(class_id)
        confidence = float(confidence)
        label = names.get(class_id, str(class_id)) if isinstance(names, dict) else names[class_id]
        label = str(label).strip()
        if label.casefold() not in ("not ok", "ok"):
            raise RuntimeError(f"The model returned an unsupported PCB class: {label}")
        coordinate = [float(value) for value in coordinate]
        if (not isfinite(confidence) or not 0 <= confidence <= 1
                or len(coordinate) != 4
                or not all(isfinite(value) for value in coordinate)):
            raise RuntimeError("The model returned invalid detection data")
        detections.append({
            "label": label,
            "confidence": round(confidence, 6),
            "box": [round(value, 2) for value in coordinate],
        })
    detections.sort(key=lambda item: item["confidence"], reverse=True)
    if not detections:
        prediction = "unknown"
        confidence = 0.0
    elif any(item["label"].casefold() == "not ok" for item in detections):
        prediction = "anomalous"
        confidence = max(item["confidence"] for item in detections
                         if item["label"].casefold() == "not ok")
    else:
        prediction = "normal"
        confidence = max(item["confidence"] for item in detections)

    return {
        "prediction": prediction,
        "confidence": confidence,
        "scores": [
            {"label": item["label"], "confidence": item["confidence"]}
            for item in detections
        ],
        "detections": detections,
    }


def encode_annotated_preview(image, detections):
    preview = image.copy()
    draw = ImageDraw.Draw(preview)
    for detection in detections:
        x1, y1, x2, y2 = detection["box"]
        color = (220, 38, 38) if detection["label"].casefold() == "not ok" else (24, 128, 56)
        draw.rectangle((x1, y1, x2, y2), outline=color, width=max(2, min(image.size) // 200))
        draw.text((max(0, x1), max(0, y1 - 14)),
                  f'{detection["label"]} {detection["confidence"]:.2f}',
                  fill=color)

    output = BytesIO()
    preview.save(output, format="JPEG", quality=90)
    return base64.b64encode(output.getvalue()).decode("ascii")


class VisualInspector:
    def __init__(self, model_path=MODEL_PATH):
        self.model_path = Path(model_path)
        self._model = None
        self._lock = Lock()

    def inspect(self, data, content_type):
        image = decode_image(data, content_type)
        with self._lock:
            if self._model is None:
                if not self.model_path.is_file():
                    raise RuntimeError(f"Inspection model not found: {self.model_path}")
                from ultralytics import YOLO

                self._model = YOLO(str(self.model_path), task="detect")
            results = self._model.predict(
                source=image,
                imgsz=MODEL_IMAGE_SIZE,
                verbose=False,
            )

        if not results:
            raise RuntimeError("The model returned no inspection result")
        prediction = format_prediction(results[0])
        prediction["preview_base64"] = encode_annotated_preview(
            image, prediction["detections"]
        )
        return prediction
