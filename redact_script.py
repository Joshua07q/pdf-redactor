import io
import json
import base64
import sys
import logging
from pikepdf import Pdf, Name, Dictionary, Array
from pdfminer.high_level import extract_pages
from pdfminer.layout import LTTextContainer, LTChar, LTRect, LTFigure, LTImage
from PyPDF2 import PdfReader # For basic text extraction fallback if pdfminer fails badly

# Configure logging to stderr so stdout is reserved for the JSON output for Node.js
logging.basicConfig(level=logging.INFO, stream=sys.stderr, format='[PYTHON LOG] %(levelname)s: %(message)s')

def find_text_bounding_boxes(pdf_data, texts_to_find):
    """
    Extracts text and their bounding boxes from a PDF using pdfminer.six.
    Returns a dictionary mapping text strings to a list of
    {"page_num": int, "bbox": (x0, y0, x1, y1)} dictionaries.
    """
    input_pdf_stream = io.BytesIO(pdf_data)
    all_found_bboxes = {text: [] for text in texts_to_find} # Store bboxes for each text
    found_texts_set = set() # To track which texts were actually found

    try:
        pages_generator = extract_pages(input_pdf_stream)
        for page_num, page_layout in enumerate(pages_generator):
            logging.info(f"Processing page {page_num + 1} (dimensions: {page_layout.width}x{page_layout.height})")

            for element in page_layout:
                if isinstance(element, LTTextContainer):
                    for text_line in element:
                        # Collect characters and their bounding boxes
                        line_chars = []
                        for char in text_line:
                            if isinstance(char, LTChar):
                                line_chars.append((char.get_text(), char.x0, char.y0, char.x1, char.y1))

                        current_line_text = "".join([c[0] for c in line_chars])
                        
                        # Find all occurrences of target_text in current_line_text
                        for target_text in texts_to_find:
                            if target_text in current_line_text:
                                found_texts_set.add(target_text)
                                start_char_index_in_line = current_line_text.find(target_text)
                                
                                while start_char_index_in_line != -1:
                                    end_char_index_in_line = start_char_index_in_line + len(target_text)

                                    target_chars_in_line = []
                                    current_char_offset = 0
                                    for char_text, x0, y0, x1, y1 in line_chars:
                                        char_len = len(char_text) # For multi-char glyphs (ligatures)
                                        if (current_char_offset + char_len > start_char_index_in_line and
                                            current_char_offset < end_char_index_in_line):
                                            target_chars_in_line.append((char_text, x0, y0, x1, y1))
                                        current_char_offset += char_len

                                    if target_chars_in_line:
                                        # Calculate a combined bounding box for the target_text
                                        min_x = min(c[1] for c in target_chars_in_line)
                                        min_y = min(c[2] for c in target_chars_in_line)
                                        max_x = max(c[3] for c in target_chars_in_line)
                                        max_y = max(c[4] for c in target_chars_in_line)

                                        bbox = (min_x, min_y, max_x, max_y)
                                        all_found_bboxes[target_text].append({
                                            "page_num": page_num,
                                            "bbox": bbox
                                        })
                                        logging.info(f"  - Found '{target_text}' at {bbox} on page {page_num}")
                                    
                                    # Find next occurrence
                                    start_char_index_in_line = current_line_text.find(target_text, start_char_index_in_line + 1)
                
                # --- OCR Integration for scanned text (Conceptual) ---
                # If you need to redact text from scanned images within the PDF,
                # you would iterate through LTImage or LTFigure elements,
                # extract their image data, run OCR (e.g., Tesseract),
                # and then match text in the OCR output, converting OCR coordinates
                # back to PDF coordinates. This is a significant additional complexity.
                # Example:
                # if isinstance(element, LTFigure) or isinstance(element, LTImage):
                #     # Extract image, run OCR, find text, get bbox, convert bbox to PDF coords.
                #     logging.debug(f"Image or Figure found on page {page_num}. OCR not implemented in this demo.")


    except Exception as e:
        logging.error(f"Error during text extraction with pdfminer.six: {e}", exc_info=True)
        # Fallback to PyPDF2 for basic text extraction if pdfminer.six fails
        logging.warning("Falling back to basic text extraction (no coordinates) due to pdfminer.six error.")
        # PyPDF2 doesn't give precise coordinates needed for redaction, so this is just for logging/debugging
        # and won't help with applying redations.
        # This branch would typically signify a failure to get precise bboxes.
        try:
            reader = PdfReader(io.BytesIO(pdf_data))
            for page_num, page_reader in enumerate(reader.pages):
                text = page_reader.extract_text()
                for target_text in texts_to_find:
                    if target_text in text:
                        logging.warning(f"'{target_text}' found on page {page_num} using PyPDF2, but no bbox available for redaction.")
                        found_texts_set.add(target_text)
        except Exception as py2_e:
            logging.error(f"Error during PyPDF2 fallback text extraction: {py2_e}")


    found_texts_list = list(found_texts_set)
    not_found_texts = [t for t in texts_to_find if t not in found_texts_set]

    return all_found_bboxes, found_texts_list, not_found_texts


def redact_pdf_with_bboxes(pdf_data, redaction_targets, redaction_color_rgb=(0, 0, 0)):
    """
    Redacts specified areas from a PDF given its binary data and a list of redaction targets.
    Uses pikepdf to apply true redactions.
    """
    input_pdf_stream = io.BytesIO(pdf_data)
    pdf = Pdf.open(input_pdf_stream)

    total_redactions_applied = 0
    # Convert RGB (0-1) to tuple for pikepdf's redaction_color
    redaction_color_tuple = (redaction_color_rgb[0], redaction_color_rgb[1], redaction_color_rgb[2])

    for target_text, bboxes_list in redaction_targets.items():
        for item in bboxes_list:
            page_num = item["page_num"]
            bbox = item["bbox"]
            if page_num < len(pdf.pages):
                page = pdf.pages[page_num]
                page.add_redaction_annotation(bbox)
                total_redactions_applied += 1
                logging.info(f"Added redaction annotation for '{target_text}' at {bbox} on page {page_num}")
            else:
                logging.warning(f"Redaction target for page {page_num} is out of bounds for PDF with {len(pdf.pages)} pages.")

    if total_redactions_applied > 0:
        pdf.apply_redactions(
            redaction_color=redaction_color_tuple,
            # fill_color=(1, 1, 1), # Optional: color to fill the redacted area (usually same as redaction_color)
            # overlay_text='REDACTED', # Optional: text to put over redacted area
            # text_align=Name.center,
        )
        logging.info(f"Successfully applied {total_redactions_applied} redactions.")
    else:
        logging.info("No redaction annotations were applied to the PDF.")

    output_pdf_stream = io.BytesIO()
    pdf.save(output_pdf_stream)
    output_pdf_stream.seek(0)
    return output_pdf_stream.getvalue()

if __name__ == "__main__":
    try:
        # Read input from stdin (JSON string passed by Node.js)
        input_json_str = sys.stdin.read()
        input_data = json.loads(input_json_str)

        pdf_base64 = input_data['pdf_file']
        texts_to_redact = input_data['texts_to_redact']
        redaction_color_rgb = tuple(input_data.get('redaction_color_rgb', [0, 0, 0])) # Default to black if not provided

        if not texts_to_redact:
            raise ValueError("texts_to_redact cannot be empty.")

        pdf_data_bytes = base64.b64decode(pdf_base64)

        # 1. Find text and their bounding boxes
        all_found_bboxes, found_texts, not_found_texts = find_text_bounding_boxes(pdf_data_bytes, texts_to_redact)
        logging.info(f"Texts found and their bounding boxes: {all_found_bboxes}")
        logging.info(f"Texts confirmed found: {found_texts}")
        logging.info(f"Texts not found: {not_found_texts}")

        # 2. Redact the PDF using the found bounding boxes
        redacted_pdf_bytes = redact_pdf_with_bboxes(
            pdf_data_bytes, all_found_bboxes, redaction_color_rgb
        )

        # Encode the redacted PDF to base64 for output to Node.js
        redacted_pdf_base64 = base64.b64encode(redacted_pdf_bytes).decode('utf-8')

        # Output result as JSON to stdout (Node.js will read this)
        output = {
            "status": "success",
            "redacted_pdf_base64": redacted_pdf_base64,
            "texts_found_and_redacted": found_texts,
            "texts_not_found": not_found_texts
        }
        print(json.dumps(output))

    except Exception as e:
        # Log the error to stderr and output a JSON error message to stdout
        logging.error(f"FATAL ERROR in redaction script: {e}", exc_info=True)
        error_output = {"status": "error", "message": str(e)}
        print(json.dumps(error_output)) # Print error to stdout for Node.js to capture
        sys.exit(1) # Exit with non-zero code to indicate failure