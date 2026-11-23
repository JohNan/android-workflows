import os
import sys
import argparse
import subprocess

try:
    from google import genai
except ImportError:
    genai = None

SUPPORTED_LOCALES = {
    "en-US": "English",
    "de-DE": "German",
    "es-ES": "Spanish",
    "fr-FR": "French",
    "sv-SE": "Swedish",
}

DEFAULT_PLAY_NOTES = {
    "en-US": "Performance improvements and bug fixes.",
    "de-DE": "Leistungsverbesserungen und Fehlerbehebungen.",
    "es-ES": "Mejoras de rendimiento y corrección de errores.",
    "fr-FR": "Améliorations des performances et corrections de bugs.",
    "sv-SE": "Prestandaförbättringar och buggfixar.",
}


def resolve_target_locales(locales_arg="auto", listings_dir="app/src/main/play/listings"):
    """Resolve target locale mapping from --locales ('auto' or comma-separated list)."""
    spec = (locales_arg or "auto").strip()
    if spec.lower() == "auto":
        discovered = []
        if os.path.isdir(listings_dir):
            for entry in sorted(os.listdir(listings_dir)):
                if entry in SUPPORTED_LOCALES and os.path.isdir(os.path.join(listings_dir, entry)):
                    discovered.append(entry)
        if not discovered:
            discovered = ["en-US"]
        elif "en-US" in discovered:
            discovered = ["en-US"] + [loc for loc in discovered if loc != "en-US"]
        return {loc: SUPPORTED_LOCALES[loc] for loc in discovered}

    selected = {}
    for raw in spec.split(","):
        loc = raw.strip()
        if not loc:
            continue
        if loc not in SUPPORTED_LOCALES:
            supported = ", ".join(SUPPORTED_LOCALES.keys())
            raise ValueError(f"Unsupported locale '{loc}'. Supported locales: {supported}")
        selected[loc] = SUPPORTED_LOCALES[loc]

    if not selected:
        raise ValueError("No valid locales specified.")
    return selected


def get_git_log(previous_tag, current_tag):
    try:
        if not previous_tag:
            cmd = ["git", "log", "--pretty=format:%s", current_tag]
        else:
            cmd = ["git", "log", "--pretty=format:%s", f"{previous_tag}..{current_tag}"]

        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return result.stdout.strip()
    except subprocess.CalledProcessError as e:
        print(f"Error getting git log: {e}")
        return ""


def select_model():
    # Hardcoded to a stable production model as per requirements
    return "gemini-3.1-flash-lite"


def truncate_play_notes(notes):
    cleaned = notes.strip()
    if len(cleaned) > 500:
        return cleaned[:497] + "..."
    return cleaned


def generate_play_notes(api_key, content, model_name, is_markdown=False):
    if genai is None:
        print("google-genai package is not available.")
        return None

    client = genai.Client(api_key=api_key)

    base_prompt = (
        "Role: Release Manager. Task: Create a clean, plain-text changelog for Google Play in English (en-US). "
        "Rules: [1. Use simple bullet points (- item). 2. STRICTLY NO markdown (no **bold**, no headers). "
        "3. No emojis. 4. Max 480 characters. 5. Ignore 'chore', 'ci', 'test' commits.] "
    )

    if is_markdown:
        prompt = base_prompt + f"Input is a Markdown release body. Summarize and format it:\n{{{content}}}"
    else:
        prompt = base_prompt + f"Input is a git log:\n{{{content}}}"

    try:
        response = client.models.generate_content(model=model_name, contents=prompt)
        return response.text
    except Exception as e:
        print(f"Error generating Play Store content: {e}")
        return None


def translate_play_notes(api_key, english_notes, target_locale, language_name, model_name):
    if genai is None:
        print("google-genai package is not available.")
        return None

    client = genai.Client(api_key=api_key)

    prompt = (
        f"Role: Release Manager. Task: Translate the following Google Play changelog into {language_name} ({target_locale}). "
        "Rules: [1. Use simple bullet points (- item). 2. STRICTLY NO markdown (no **bold**, no headers). "
        "3. No emojis. 4. Max 480 characters. 5. Output ONLY the translated changelog text.]\n"
        f"Input Changelog:\n{{{english_notes}}}"
    )

    try:
        response = client.models.generate_content(model=model_name, contents=prompt)
        return response.text
    except Exception as e:
        print(f"Error translating Play Store content to {target_locale}: {e}")
        return None


def generate_all_play_notes(api_key, content, is_markdown=False, locales=None):
    target_locales = locales or SUPPORTED_LOCALES

    if not api_key:
        print("GEMINI_API_KEY not found. Using default notes for all locales.")
        return {
            locale: DEFAULT_PLAY_NOTES.get(locale, DEFAULT_PLAY_NOTES["en-US"])
            for locale in target_locales
        }

    model_name = select_model()
    print(f"Selected model: {model_name}")

    generated_en = generate_play_notes(api_key, content, model_name, is_markdown=is_markdown)
    if not generated_en or not generated_en.strip():
        return {
            locale: DEFAULT_PLAY_NOTES.get(locale, DEFAULT_PLAY_NOTES["en-US"])
            for locale in target_locales
        }

    en_notes = truncate_play_notes(generated_en)
    notes_by_locale = {}

    for locale, language_name in target_locales.items():
        if locale == "en-US":
            notes_by_locale[locale] = en_notes
        else:
            translated = translate_play_notes(api_key, en_notes, locale, language_name, model_name)
            if translated and translated.strip():
                notes_by_locale[locale] = truncate_play_notes(translated)
            else:
                notes_by_locale[locale] = DEFAULT_PLAY_NOTES.get(locale, DEFAULT_PLAY_NOTES["en-US"])

    return notes_by_locale


def resolve_whatsnew_directory(output_target):
    basename = os.path.basename(output_target.rstrip("/\\"))
    if basename.startswith("whatsnew-"):
        return os.path.dirname(output_target.rstrip("/\\")) or "."
    return output_target


def write_whatsnew_files(output_target, notes_by_locale):
    whatsnew_dir = resolve_whatsnew_directory(output_target)
    os.makedirs(whatsnew_dir, exist_ok=True)
    written_paths = []

    for locale, notes in notes_by_locale.items():
        file_path = os.path.join(whatsnew_dir, f"whatsnew-{locale}")
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(notes)
        print(f"Play Store notes ({locale}) written to {file_path}")
        written_paths.append(file_path)

    return written_paths


def generate_github_notes(api_key, log_content, model_name):
    if genai is None:
        print("google-genai package is not available.")
        return None

    client = genai.Client(api_key=api_key)

    prompt = (
        "Role: Release Manager. Task: Create a clean, professional release note in Markdown for GitHub.\n"
        "Audience: Non-technical end-users.\n"
        "Style: Simple, natural language.\n"
        "Strict Rules:\n"
        "1. STRIP ALL emojis (e.g., 🛡️, 🎨).\n"
        "2. STRIP ALL issue/PR numbers (e.g., (#498), #123).\n"
        "3. STRIP ALL risk assessments or tags (e.g., [MEDIUM], [HIGH]).\n"
        "4. STRIP ALL internal component prefixes (e.g., Sentinel:, Palette:, Bolt:).\n"
        "5. Remove technical chores, CI updates, and test-only changes.\n"
        "6. Group changes logically if possible, but keep it simple.\n\n"
        f"Input Git Log:\n{log_content}"
    )

    try:
        response = client.models.generate_content(model=model_name, contents=prompt)
        return response.text
    except Exception as e:
        print(f"Error generating GitHub content: {e}")
        return None


def main():
    parser = argparse.ArgumentParser(description="Generate release notes using Gemini.")
    parser.add_argument("--convert-from-markdown", help="Path to input Markdown file to convert to Play Store format", default=None)
    parser.add_argument("previous_tag", help="The previous git tag", nargs="?")
    parser.add_argument("current_tag", help="The current git tag", nargs="?")
    parser.add_argument("output_file", help="Output directory (or whatsnew-<locale> path) for Google Play notes")
    parser.add_argument("--draft-file", help="Path to existing draft notes file (optional)", default=None)
    parser.add_argument("--github-output", help="Output file for GitHub release notes (optional)", default=None)
    parser.add_argument("--locales", help="Comma-separated locale list or 'auto' (default: auto)", default="auto")

    args = parser.parse_args()
    api_key = os.environ.get("GEMINI_API_KEY")

    try:
        target_locales = resolve_target_locales(args.locales)
    except ValueError as e:
        print(f"Error: {e}")
        sys.exit(1)

    # Mode: Convert Markdown (from GitHub Release Body) to Play Store notes
    if args.convert_from_markdown:
        if not os.path.exists(args.convert_from_markdown):
            print(f"Error: Input file {args.convert_from_markdown} not found.")
            sys.exit(1)

        with open(args.convert_from_markdown, "r", encoding="utf-8") as f:
            markdown_content = f.read()

        notes_by_locale = generate_all_play_notes(api_key, markdown_content, is_markdown=True, locales=target_locales)
        write_whatsnew_files(args.output_file, notes_by_locale)
        return

    # Mode: Generate from Git Log / Draft File
    if args.previous_tag is None or not args.current_tag:
        print("Error: previous_tag and current_tag are required unless --convert-from-markdown is used.")
        sys.exit(1)

    previous_tag = args.previous_tag
    current_tag = args.current_tag

    # Handle case where previous_tag is passed as "" or empty string from shell
    if previous_tag in ('""', "''", ""):
        previous_tag = ""

    log_content = ""
    if args.draft_file and os.path.exists(args.draft_file):
        print(f"Reading log content from {args.draft_file}")
        with open(args.draft_file, "r", encoding="utf-8") as f:
            log_content = f.read()
    else:
        print("Fetching log content from git history")
        log_content = get_git_log(previous_tag, current_tag)

    if not log_content:
        print("No log content found.")
        log_content = DEFAULT_PLAY_NOTES["en-US"]

    notes_by_locale = generate_all_play_notes(api_key, log_content, is_markdown=False, locales=target_locales)
    write_whatsnew_files(args.output_file, notes_by_locale)

    # Generate and write GitHub notes if requested
    if args.github_output:
        github_notes = log_content
        if api_key:
            model_name = select_model()
            generated_github = generate_github_notes(api_key, log_content, model_name)
            if generated_github:
                github_notes = generated_github.strip()

        dirname_github = os.path.dirname(args.github_output)
        if dirname_github:
            os.makedirs(dirname_github, exist_ok=True)

        with open(args.github_output, "w", encoding="utf-8") as f:
            f.write(github_notes)
        print(f"GitHub notes written to {args.github_output}")


if __name__ == "__main__":
    main()
