# AIReqs - AI-Powered Movie Dialogue Request Bot

Automatically generates and suggests movie dialogue requests for Kinobot using AI.

## Features

- Fetches trending/popular movies from TMDB or Radarr
- Uses DeepSeek AI to intelligently select interesting dialogue from subtitles
- Posts suggestions to Discord with reaction-based approval
- Automatically executes approved requests via Kinobot API
- Caches selections to avoid duplicates

## Architecture

Built following SOLID principles with clean dependency injection:

- **Use Cases**: `GatherTrendingContent`, `CreateDialogueRequest`, `SendDialogueSuggestions`
- **Protocols**: All external dependencies use Protocol interfaces for testability
- **Providers**: Pluggable content sources (TMDB, Radarr, multi-provider)
- **Repositories**: In-memory and JSON-based persistence

## Setup

1. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

2. **Configure the bot**:
   ```bash
   cp suggester.example.yaml suggester.yaml
   # Edit suggester.yaml with your API keys and settings
   ```

3. **Run the bot**:
   ```bash
   python run_suggestion_bot.py
   ```

## Required API Keys

- **DeepSeek**: AI model for dialogue selection
- **Kinobot**: Movie frame generation API
- **TMDB** (optional): Trending movie data
- **Radarr** (optional): Local library integration
- **Discord**: Bot token and channel IDs

## Configuration

Uses YAML configuration via Dynaconf. See `suggester.example.yaml` for all available options.

## Testing

To run tests without Discord integration:

1. **Create test configuration**:
   ```bash
   cp suggester.test.example.yaml suggester.test.yaml
   # Edit suggester.test.yaml with your test API keys
   ```

2. **Run tests**:
   ```bash
   python test_suggestion_bot.py
   ```

## Security

**⚠️ Never commit these files to version control:**
- `suggester.yaml` (your actual configuration with real API keys)
- `suggester.test.yaml` (test configuration with real API keys)
- Any files in `data/` or `logs/` directories
- Any files in `test_data/` directory

**API Key Security Best Practices:**
- Keep all API keys secret and never share them
- Rotate keys immediately if accidentally exposed
- Use environment variables in production deployments
- Review `.gitignore` to ensure sensitive files are excluded
- Never commit configuration files with real credentials

**If you accidentally commit secrets:**
1. Rotate all exposed API keys immediately
2. Use `git filter-branch` or BFG Repo-Cleaner to remove them from history
3. Force push the cleaned repository

## Docker Deployment

Build and run using Docker:

```bash
# Build the image
docker build -t aireqs .

# Run with mounted configuration
docker run -d \
  --name aireqs-bot \
  -v $(pwd)/suggester.yaml:/app/suggester.yaml:ro \
  -v $(pwd)/data:/app/data \
  aireqs
```

## License

GPL (see LICENSE file)
