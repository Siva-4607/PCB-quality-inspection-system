from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import unittest

from PIL import Image

from inspection import (
    MODEL_IMAGE_SIZE,
    MODEL_PATH,
    decode_image,
    encode_annotated_preview,
    format_prediction,
)


class InspectionTests(unittest.TestCase):
    def png_bytes(self, size=(24, 16)):
        image = Image.new("RGB", size, color="gray")
        data = BytesIO()
        image.save(data, format="PNG")
        return data.getvalue()

    def test_decodes_supported_image_as_rgb(self):
        image = decode_image(self.png_bytes(), "image/png")

        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (24, 16))

    def test_rejects_mismatched_mime_type_and_image_content(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            decode_image(self.png_bytes(), "image/jpeg")

    def test_rejects_undecodable_image(self):
        with self.assertRaisesRegex(ValueError, "could not be decoded"):
            decode_image(b"not an image", "image/png")

    def test_rejects_images_over_pixel_limit(self):
        with self.assertRaisesRegex(ValueError, "dimensions exceed"):
            decode_image(self.png_bytes((4000, 4000)), "image/png")

    def test_rejects_images_over_size_limit(self):
        with self.assertRaisesRegex(ValueError, "8 MB"):
            decode_image(b"x" * (8 * 1024 * 1024 + 1), "image/png")

    def test_uses_requested_detection_model_and_640_pixel_inference(self):
        self.assertEqual(MODEL_PATH, (
            Path.home()
            / "Downloads"
            / "pcb inspection demo.v2i.yolov8"
            / "pcb_yolov8n.pt"
        ))
        self.assertEqual(MODEL_IMAGE_SIZE, 640)

    def test_formats_detector_boxes_and_prioritizes_not_ok(self):
        result = SimpleNamespace(
            names={0: "not ok", 1: "ok"},
            boxes=SimpleNamespace(
                cls=[1, 0],
                conf=[0.92, 0.81],
                xyxy=[[1, 2, 10, 12], [4, 5, 15, 16]],
            ),
        )

        prediction = format_prediction(result)

        self.assertEqual(prediction["prediction"], "anomalous")
        self.assertEqual(prediction["confidence"], 0.81)
        self.assertEqual([item["label"] for item in prediction["detections"]],
                         ["ok", "not ok"])
        self.assertEqual(prediction["detections"][1]["box"], [4.0, 5.0, 15.0, 16.0])

    def test_formats_empty_detector_result_as_unknown(self):
        prediction = format_prediction(SimpleNamespace(
            names={0: "not ok", 1: "ok"},
            boxes=SimpleNamespace(cls=[], conf=[], xyxy=[]),
        ))

        self.assertEqual(prediction["prediction"], "unknown")
        self.assertEqual(prediction["confidence"], 0.0)
        self.assertEqual(prediction["detections"], [])

    def test_encodes_preview_with_detection_boxes(self):
        image = Image.new("RGB", (24, 16), color="gray")
        encoded = encode_annotated_preview(image, [{
            "label": "not ok",
            "confidence": 0.9,
            "box": [1, 2, 12, 14],
        }])

        self.assertTrue(encoded)


if __name__ == "__main__":
    unittest.main()
