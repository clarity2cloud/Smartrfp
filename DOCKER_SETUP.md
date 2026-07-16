# SmartRFP Docker Setup & Testing Guide

This guide walks through setting up and testing SmartRFP with Docker Compose.

## Prerequisites

- Docker Desktop installed and running (version 29.0+)
- Docker Compose (version 2.0+)
- 4GB+ RAM available
- 2GB disk space minimum

Check your installation:
```bash
docker --version
docker-compose --version
```

---

## Step 1: Clone & Configure

```bash
# Clone the repository
git clone https://github.com/clarity2cloud/open-source-smartrfp-thq-backend.git
cd open-source-smartrfp-thq-backend

# Copy environment template
cp .env.example .env

# Edit .env with your credentials (REQUIRED):
# - NVIDIA_API_KEY: Get from https://build.nvidia.com
# - APPWRITE_ENDPOINT: Cloud or self-hosted Appwrite URL
# - APPWRITE_PROJECT_ID: Your Appwrite project ID
# - APPWRITE_API_KEY: Your Appwrite API key
```

**Required values in .env:**
```
NVIDIA_API_KEY=nvapi-your-key-here
APPWRITE_ENDPOINT=https://cloud.appwrite.io/v1
APPWRITE_PROJECT_ID=your-project-id
APPWRITE_API_KEY=your-api-key
```

---

## Step 2: Start Services

```bash
# Start all services (detached mode)
docker-compose up -d

# Output should show:
# ✓ Creating smartrfp-redis
# ✓ Creating smartrfp-qdrant
# ✓ Creating smartrfp-backend
```

---

## Step 3: Verify Services Are Running

### Check all containers are running:
```bash
docker-compose ps
```

Expected output:
```
NAME                    STATUS              PORTS
smartrfp-backend        Up 2 minutes        0.0.0.0:8000->8000/tcp
smartrfp-redis          Up 2 minutes        0.0.0.0:6379->6379/tcp
smartrfp-qdrant         Up 2 minutes        0.0.0.0:6333->6333/tcp
```

### Check service logs:
```bash
# SmartRFP Backend logs
docker-compose logs smartrfp

# Expected output includes:
# INFO:     Uvicorn running on http://0.0.0.0:8000
# INFO:     Started server process
```

---

## Step 4: Test Health Endpoint

The most important verification - test if the API is responding:

```bash
# Test basic health check
curl http://localhost:8000/health
```

**Expected response (SUCCESS):**
```json
{
  "status": "healthy",
  "env": "development"
}
```

**If you get a connection error:**
- Wait 10-15 seconds for the container to fully start
- Check logs: `docker-compose logs smartrfp`
- Verify port 8000 is not in use: `netstat -an | grep 8000`

---

## Step 5: Test Deep Health Check

```bash
# Test database and LLM connectivity
curl http://localhost:8000/health/deep
```

**Expected response (SUCCESS):**
```json
{
  "env": "development",
  "status": "healthy",
  "checks": {
    "database": {
      "status": "ok",
      "latency_ms": 150
    },
    "nvidia_nim": {
      "status": "ok",
      "latency_ms": 500
    }
  }
}
```

**If database check fails:**
- Verify APPWRITE_ENDPOINT, PROJECT_ID, and API_KEY in .env
- Make sure Appwrite is accessible from your machine
- Check firewall/VPN settings

**If NVIDIA NIM check fails:**
- Verify NVIDIA_API_KEY is correct in .env
- Check if you have internet connectivity
- Verify your NVIDIA NIM API key hasn't expired

---

## Step 6: Access Swagger UI

Open your browser and navigate to:
```
http://localhost:8000/docs
```

You should see the interactive Swagger API documentation with all endpoints.

---

## Step 7: Test File Upload (Optional)

Create a test PDF or use an existing one, then:

```bash
# Upload an RFP
curl -X POST http://localhost:8000/api/v1/rfps/upload-and-parse \
  -F "files=@your-rfp.pdf" \
  -F "title=Test RFP"
```

**Expected response:**
```json
{
  "rfp_id": "6a51ebc9003db5db5dd4",
  "title": "Test RFP",
  "status": "parsing",
  "message": "RFP uploaded successfully. Processing started in background."
}
```

---

## Common Issues & Solutions

### Issue 1: "Cannot connect to Docker daemon"
**Solution:**
- Ensure Docker Desktop is running
- On Mac/Linux: `sudo systemctl start docker`
- On Windows: Start Docker Desktop from Start Menu

### Issue 2: "Port 8000 already in use"
**Solution:**
```bash
# Find what's using port 8000
netstat -an | grep 8000
lsof -i :8000  # Mac/Linux

# Either kill the process or change port in docker-compose.yml
# Change: 0.0.0.0:8000:8000
# To:     0.0.0.0:8001:8000
```

### Issue 3: "health check failed"
**Solution:**
```bash
# Check detailed logs
docker-compose logs smartrfp --tail 50

# Common causes:
# 1. Missing environment variables → Check .env file
# 2. Invalid Appwrite credentials → Test in .env.example format
# 3. No internet → Required for NVIDIA NIM API calls
# 4. Firewall blocking → Check your firewall settings
```

### Issue 4: Redis connection errors
**Solution:**
```bash
# Redis is optional - SmartRFP falls back to in-memory caching
# If you don't need Redis, you can disable it:
docker-compose stop redis
# SmartRFP will continue working with in-memory cache
```

### Issue 5: Qdrant connection errors
**Solution:**
```bash
# Qdrant is optional - SmartRFP falls back to Appwrite storage
# If you don't need Qdrant, you can disable it:
docker-compose stop qdrant
# SmartRFP will continue working with Appwrite embeddings
```

---

## Step 8: Useful Docker Commands

```bash
# View running containers
docker-compose ps

# View all logs
docker-compose logs

# View logs for specific service
docker-compose logs smartrfp
docker-compose logs redis
docker-compose logs qdrant

# Follow logs in real-time
docker-compose logs -f smartrfp

# Stop all services (keeps data)
docker-compose stop

# Start stopped services
docker-compose start

# Restart all services
docker-compose restart

# Stop and remove containers (keeps volumes/data)
docker-compose down

# Stop, remove containers AND volumes (full cleanup)
docker-compose down -v

# View resource usage
docker stats

# Access container shell (for debugging)
docker exec -it smartrfp-backend bash
docker exec -it smartrfp-redis redis-cli

# Check service status
docker-compose ps smartrfp
docker-compose logs smartrfp --tail 20
```

---

## Step 9: Production Deployment

For production, consider:

1. **Environment Variables**: Use proper secrets management
   ```bash
   docker-compose --env-file /secure/path/.env.production up -d
   ```

2. **Resource Limits**: Add to docker-compose.yml
   ```yaml
   smartrfp:
     deploy:
       resources:
         limits:
           cpus: '2'
           memory: 2G
   ```

3. **Persistent Volumes**: Already configured in docker-compose.yml
   - `redis-data`: Redis persistence
   - `qdrant-data`: Qdrant vector database persistence

4. **Scaling**: Run multiple replicas
   ```bash
   docker-compose up -d --scale smartrfp=3
   ```

5. **Load Balancing**: Put nginx/Traefik in front
   ```yaml
   traefik:
     image: traefik:latest
     ports:
       - "80:80"
       - "443:443"
   ```

6. **Monitoring**: Add monitoring services
   ```bash
   docker-compose up -d smartrfp redis qdrant prometheus grafana
   ```

---

## Success Checklist

- [ ] Docker and Docker Compose installed
- [ ] `.env` file configured with credentials
- [ ] `docker-compose up -d` runs without errors
- [ ] `docker-compose ps` shows 3 services running
- [ ] `curl http://localhost:8000/health` returns `{"status":"healthy","env":"development"}`
- [ ] `curl http://localhost:8000/health/deep` shows database and NVIDIA NIM checks passing
- [ ] Swagger UI accessible at `http://localhost:8000/docs`
- [ ] Test RFP upload works (optional)

---

## Next Steps

1. **Explore the API**: Visit `http://localhost:8000/docs` to test endpoints
2. **Upload an RFP**: Test the full pipeline with a real document
3. **Build a Frontend**: Connect your UI to the backend API
4. **Deploy**: Follow production deployment steps above

---

## Getting Help

- **Logs are your best friend**: `docker-compose logs smartrfp`
- **Check .env**: Most issues are missing/incorrect credentials
- **GitHub Issues**: https://github.com/clarity2cloud/open-source-smartrfp-thq-backend/issues
- **NVIDIA NIM Docs**: https://build.nvidia.com
- **Appwrite Docs**: https://appwrite.io

---

**Happy RFP Processing! 🚀**
