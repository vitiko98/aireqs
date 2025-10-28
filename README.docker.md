# Docker Deployment Guide

This guide explains how to build and run the AIReqs Discord bot using Docker.

## Prerequisites

- Docker Engine 20.10+ or Docker Desktop
- Docker Compose 2.0+ (included with Docker Desktop)
- Configuration file: `suggester.yaml`

## Quick Start

### 1. Build the Image

```bash
docker-compose build
```

Or build manually:

```bash
docker build -t aireqs-bot:latest .
```

### 2. Prepare Configuration

Create your configuration file in the project root:

- `suggester.yaml` - Application settings and API keys

This will be mounted as a read-only volume.

Example configuration structure:
```yaml
discord:
  bot_token: "your_discord_bot_token"
  channel_id: 123456789
  user_id: "your_user_id"
  username: "mr kino"

api:
  deepseek_api_key: "your_deepseek_key"
  kinobot_base_url: "https://kinobot.xyz"
  kinobot_api_key: "your_kinobot_key"
  tmdb_api_key: "your_tmdb_key"

content:
  tmdb:
    enabled: true
  radarr:
    enabled: false
    base_url: "http://localhost:7878"
    api_key: "your_radarr_key"
    year_range_start: 2000
    year_range_end: 2024

paths:
  cache_dir: "./data/cache"
  tracker_file: "./data/tracker.json"
  log_file: "./logs/bot.log"

# ... more configuration
```

### 3. Run the Bot

Using Docker Compose (recommended):

```bash
docker-compose up -d
```

Or run manually:

```bash
docker run -d \
  --name aireqs-bot \
  --restart unless-stopped \
  -v $(pwd)/suggester.yaml:/app/suggester.yaml:ro \
  -v $(pwd)/data:/app/data \
  -v $(pwd)/logs:/app/logs \
  aireqs-bot:latest
```

## Management Commands

### View Logs

```bash
# Follow logs in real-time
docker-compose logs -f

# View last 100 lines
docker-compose logs --tail=100
```

### Stop the Bot

```bash
docker-compose down
```

### Restart the Bot

```bash
docker-compose restart
```

### Update and Redeploy

```bash
# Pull latest code
git pull

# Rebuild and restart
docker-compose up -d --build
```

## Data Persistence

The following directories are mounted as volumes for data persistence:

- `./data` - Cache files, tracking data
- `./logs` - Application logs

These directories will be created automatically if they don't exist.

## Configuration

### Environment Variables

You can override settings using environment variables in `docker-compose.yml`:

```yaml
environment:
  - PYTHONUNBUFFERED=1
  - DISCORD__BOT_TOKEN=your_token_here
```

### Resource Limits

Adjust CPU and memory limits in `docker-compose.yml`:

```yaml
deploy:
  resources:
    limits:
      cpus: '2'
      memory: 1G
```

## Troubleshooting

### Check Container Status

```bash
docker-compose ps
```

### Access Container Shell

```bash
docker-compose exec aireqs-bot bash
```

### View Resource Usage

```bash
docker stats aireqs-bot
```

### Rebuild from Scratch

```bash
docker-compose down
docker-compose build --no-cache
docker-compose up -d
```

### Configuration Errors

If the bot fails to start with configuration errors:

1. Check that `suggester.yaml` exists in the project root
2. Verify all required fields are present
3. Check the logs: `docker-compose logs`

### Permission Issues

If you encounter permission issues with data directories:

```bash
# Fix ownership (Linux/Mac)
sudo chown -R 1000:1000 data/ logs/
```

## Security Best Practices

1. **Never commit secrets** - Keep `suggester.yaml` out of version control
2. **Use read-only mounts** - Configuration files are mounted as `:ro`
3. **Non-root user** - Container runs as user `appuser` (UID 1000)
4. **Minimal base image** - Uses `python:3.11-slim` for smaller attack surface
5. **Resource limits** - Prevents resource exhaustion

## Image Size Optimization

The multi-stage build produces a minimal image:

- Build stage: Compiles dependencies
- Runtime stage: Only includes necessary files
- No build tools in final image
- Virtual environment for isolated dependencies

Check image size:

```bash
docker images aireqs-bot
```

Expected size: ~200-300MB (compared to 1GB+ without optimization)

## Production Deployment

For production environments:

1. **Container Orchestration**: Use Kubernetes, Docker Swarm, or similar
2. **Logging**: Set up log aggregation (ELK stack, Loki, etc.)
3. **Monitoring**: Configure health checks and alerting
4. **Secrets Management**: Use Docker Secrets, Kubernetes Secrets, or Vault
5. **Backups**: Implement automated backups of the `data` directory
6. **Updates**: Set up CI/CD pipeline for automated deployments

### Example Kubernetes Deployment

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: aireqs-bot
spec:
  replicas: 1
  selector:
    matchLabels:
      app: aireqs-bot
  template:
    metadata:
      labels:
        app: aireqs-bot
    spec:
      containers:
      - name: aireqs-bot
        image: aireqs-bot:latest
        resources:
          limits:
            memory: "1Gi"
            cpu: "2"
          requests:
            memory: "256Mi"
            cpu: "500m"
        volumeMounts:
        - name: config
          mountPath: /app/suggester.yaml
          subPath: suggester.yaml
          readOnly: true
        - name: data
          mountPath: /app/data
        - name: logs
          mountPath: /app/logs
      volumes:
      - name: config
        secret:
          secretName: aireqs-config
      - name: data
        persistentVolumeClaim:
          claimName: aireqs-data
      - name: logs
        persistentVolumeClaim:
          claimName: aireqs-logs
```

## Advanced Usage

### Custom Command

Run with custom arguments:

```bash
docker-compose run --rm aireqs-bot python run_suggestion_bot.py --config custom.yaml
```

### Development Mode

Mount source code for live development:

```yaml
volumes:
  - ./aireqs:/app/aireqs
  - ./run_suggestion_bot.py:/app/run_suggestion_bot.py
  - ./suggester.yaml:/app/suggester.yaml:ro
```

Then restart on code changes:

```bash
docker-compose restart
```

### Running Tests

```bash
# Run tests inside container
docker-compose run --rm aireqs-bot pytest

# Run specific test file
docker-compose run --rm aireqs-bot pytest test_suggestion_bot.py
```

## Architecture

The Docker setup follows these principles:

- **Multi-stage build**: Separates build and runtime dependencies
- **Minimal base image**: Uses Python slim variant
- **Non-root user**: Runs as unprivileged user for security
- **Volume mounts**: Separates code, config, and data
- **Health checks**: Monitors container health
- **Resource limits**: Prevents resource exhaustion

## Support

For issues or questions:

1. Check the logs: `docker-compose logs -f`
2. Verify configuration: `docker-compose config`
3. Review this documentation
4. Check the main project README
