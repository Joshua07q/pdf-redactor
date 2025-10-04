const express = require('express');
const bodyParser = require('body-parser');
const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');
const dotenv = require('dotenv'); // For environment variables

// Load environment variables from .env file
dotenv.config();

const app = express();
const port = process.env.PORT || 3000; // Use port from .env or default to 3000

// Use body-parser to parse JSON bodies. Increased limit for potentially large PDFs.
app.use(bodyParser.json({ limit: '100mb' }));

// Health check endpoint
app.get('/', (req, res) => {
    res.status(200).send('Node.js PDF Redaction API is running!');
});

// Endpoint for PDF redaction
app.post('/api/redact-pdf', (req, res) => {
    const { pdf_file, texts_to_redact, redaction_color_rgb } = req.body;

    // Input validation
    if (!pdf_file) {
        return res.status(400).json({ error: 'Missing "pdf_file" (base64 encoded PDF) in request body.' });
    }
    if (!texts_to_redact || !Array.isArray(texts_to_redact) || texts_to_redact.length === 0) {
        return res.status(400).json({ error: 'Missing or invalid "texts_to_redact" (must be a non-empty array of strings).' });
    }
    if (redaction_color_rgb && (!Array.isArray(redaction_color_rgb) || redaction_color_rgb.length !== 3 || !redaction_color_rgb.every(c => typeof c === 'number' && c >= 0 && c <= 1))) {
        return res.status(400).json({ error: 'Invalid "redaction_color_rgb". Must be an array of 3 numbers [R, G, B] between 0 and 1.' });
    }

    const pythonScriptPath = path.join(__dirname, 'redact_script.py');

    // Determine python executable: prefer an explicit .venv python (project root .venv)
    // Allow override via environment variable PYTHON_EXECUTABLE for flexibility.
    const venvPython = process.env.PYTHON_EXECUTABLE || path.join(__dirname, '..', '.venv', 'Scripts', process.platform === 'win32' ? 'python.exe' : 'python3');
    const pythonCmd = fs.existsSync(venvPython) ? venvPython : (process.platform === 'win32' ? 'python' : 'python3');
    console.log(`Using python executable for subprocess: ${pythonCmd}`);

    // Spawn the Python process using the chosen python executable so it uses the correct venv
    const pythonProcess = spawn(pythonCmd, [pythonScriptPath]);

    let pythonOutput = '';
    let pythonError = '';

    // Send input data to Python script via stdin
    // This is more efficient for large inputs than command line arguments.
    pythonProcess.stdin.write(JSON.stringify({
        pdf_file,
        texts_to_redact,
        redaction_color_rgb: redaction_color_rgb || [0, 0, 0] // Default to black
    }));
    pythonProcess.stdin.end(); // Important: Signal end of input to the Python script

    // Collect data from python script's stdout (the JSON result)
    pythonProcess.stdout.on('data', (data) => {
        pythonOutput += data.toString();
    });

    // Collect data from python script's stderr (for logging/errors from Python script)
    pythonProcess.stderr.on('data', (data) => {
        pythonError += data.toString();
        // Log Python's stderr output to Node.js console for debugging
        console.error(`[PYTHON STDERR]: ${data.toString().trim()}`);
    });

    // Handle process close event
    pythonProcess.on('close', (code) => {
        if (code !== 0) {
            console.error(`Python script exited with non-zero code ${code}.`);
            console.error(`[PYTHON FINAL STDERR]:\n${pythonError}`);
            return res.status(500).json({
                error: 'PDF redaction failed in Python script.',
                details: pythonError || 'No specific error message from Python script.'
            });
        }

        try {
            // Attempt to parse the JSON output from Python script's stdout
            const result = JSON.parse(pythonOutput);

            if (result.status === 'success') {
                // If Python script indicates success, send its result back
                res.status(200).json(result);
            } else {
                // If Python script indicates an error but exited with code 0
                console.error(`Python script reported an error: ${result.message}`);
                res.status(500).json({
                    error: 'PDF redaction script reported an error.',
                    details: result.message
                });
            }
        } catch (parseError) {
            console.error('Failed to parse Python script output:', parseError);
            console.error('Raw Python Output (for debugging):', pythonOutput);
            res.status(500).json({
                error: 'Failed to parse response from redaction script.',
                details: parseError.message,
                rawOutput: pythonOutput
                // Note: Consider removing rawOutput in production for security
            });
        }
    });

    // Handle errors if the Python process itself fails to spawn
    pythonProcess.on('error', (err) => {
        console.error('Failed to start Python subprocess:', err);
        res.status(500).json({ error: 'Failed to execute redaction script.', details: err.message });
    });
});

// Start the Node.js server
app.listen(port, () => {
    console.log(`Node.js PDF Redaction API listening at http://localhost:${port}`);
    console.log(`Using Python script at: ${path.join(__dirname, 'redact_script.py')}`);
});