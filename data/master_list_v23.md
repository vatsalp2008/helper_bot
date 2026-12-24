# COMPLETE PROJECT MASTER LIST
## Vatsal Patel - Portfolio Projects & Professional Experience

**Last Updated:** November 2026
**Total Projects:** 27
**Total Professional Experience:** 6 positions
**GitHub Profile:** https://github.com/vatsalp2008

---

## TABLE OF CONTENTS

1. [All Projects Overview](#all-projects-overview)
2. [Project Details](#project-details)
3. [Professional Experience](#professional-experience)
4. [Summary Statistics](#summary-statistics)
5. [GitHub Links Quick Reference](#github-links-quick-reference)
6. [Skills & Technologies](#skills--technologies)
7. [Career Positioning](#career-positioning)
8. [Portfolio Highlights](#portfolio-highlights)

---

## ALL PROJECTS OVERVIEW

| # | Project Name | Category | Timeline | Status |
|---|-------------|----------|----------|--------|
| 1 | StreamLine | Distributed Systems | Dec 2025 - Jan 2026 | Complete |
| 2 | E-commerce Platform | Microservices | Jun 2024 - Aug 2024 | Complete |
| 3 | Intelligent Chess AI | Agentic AI | Sep 2025 - Nov 2025 | Complete |
| 4 | AI Agent Discovery | Agentic AI | Nov 2025 - Dec 2025 | Complete |
| 5 | F1 Analytics Dashboard | ML + Visualization | Jun 2025 - Oct 2025 | Complete |
| 6 | Investment Prediction | ML/Deep Learning | Jan 2025 - May 2025 | Complete |
| 7 | E-commerce Recommendation | ML/RecSys | Jun 2024 - Aug 2024 | Complete |
| 8 | NutriTrack | Full-Stack Web | Dec 2025 - Jan 2026 | Complete |
| 9 | Seattle Transit | Algorithms | Sep 2025 - Oct 2025 | Complete |
| 10 | Housing Price Prediction | ML/Regression | Sep 2024 - Dec 2024 | Complete |
| 11 | MoodMeals | AI + PWA | Mar 2026 - Apr 2026 | Complete |
| 12 | Traffic Accident Severity | ML/Classification | Mar 2026 - Apr 2026 | Complete |
| 13 | theManager (Decidr Code) | Developer Tools | Apr 2026 - May 2026 | Complete |
| 14 | FORUM | Civic Tech Research | Apr 2026 - Present | In Progress (v0.4 blind test) |
| 15 | SWARM | Agentic Platform | Apr 2026 - May 2026 | Complete |
| 16 | Wardrobe | iOS Native App | Jun 2026 - Jul 2026 | Complete |
| 17 | PulseTrader | Real-time Streaming | Jun 2026 - Jul 2026 | Complete |
| 18 | ScenarioForge | AV Simulation | Jun 2026 - Jul 2026 | Complete |
| 19 | PerceptNet | AV Perception | Jun 2026 - Jul 2026 | Complete |
| 20 | TransitLens | Android Accessibility | Jun 2026 - Jul 2026 | Complete |
| 21 | ExperimentIQ | Data/Analytics Platform | Jul 2026 - Aug 2026 | Complete |
| 22 | Open Source: spiceai/spiceai | Distributed Data Systems | Jul 2026 - Present | Merged (PRs #13507, #13508, #13510) |
| 23 | Open Source: chef/chef | Configuration Management | Aug 2026 - Present | Merged (2026-08-31) |
| 24 | EchoCoach | Voice AI / Agentic AI | Jun 2026 - Jul 2026 | Complete |
| 25 | Afterglow | Computer Vision / Real-Time Graphics | Sep 2026 - Oct 2026 | Complete |
| 26 | PNWER Trade & Tariffs: Cross-Border Trade & Tariff Explorer | Data/Policy Analytics Platform | Sep 2026 - Dec 2026 | Complete |
| 27 | Deskscope | Computer Vision / AR | Sep 2026 - Dec 2026 | Complete |

---

## PROJECT DETAILS

### PROJECT 1: StreamLine - Distributed Messaging Engine
**Timeline:** December 2025 - January 2026
**GitHub:** https://github.com/vatsalp2008/StreamLine-Distributed-Messaging-Engine
**Technologies:** Java 21, Spring Boot, WebSocket, JPA, H2 Database, Maven, Async Processing

**Description:**
- Built a high-performance distributed messaging system in Java 21 and Spring Boot with real-time WebSocket communication and event-driven architecture
- Implemented asynchronous persistence via JPA with an H2 database to decouple message storage from real-time operations
- Designed thread-safe concurrent operations using ConcurrentHashMap and CopyOnWriteArrayList for high-concurrency scenarios
- Built load testing and latency analysis tooling to measure p99 latency and system throughput
- Added automatic message history replay (last 50 messages) for context on user join

**Key Metrics:** Low-latency WebSocket messaging | p99 latency testing | Thread-safe concurrent operations | Automatic history replay (50 messages)

---

### PROJECT 2: E-commerce Platform (Microservices Architecture)
**Timeline:** June 2024 - August 2024
**GitHub:** https://github.com/vatsalp2008/E-commerce-Platform
**Technologies:** Java 17, Spring Boot 3.2, React, TypeScript, Go, Kafka, Docker, Kubernetes, Terraform, AWS (ECS, RDS, VPC, IAM), Azure (Cosmos DB), Sentry, CloudWatch, Microservices, Event-Driven Architecture

**Description:**
- Architected a production-grade, event-driven e-commerce platform with 9 independent microservices (API Gateway, Product, Inventory, User, Cart, Order, Payment, Notification, plus a Go-based service), each with its own dedicated database
- The Notification service is specifically built in Go, distinguishing it from the Java-based core services
- Implemented a choreography-based Saga pattern for distributed transactions and eventual consistency across services
- Used a transactional outbox pattern with Kafka event streaming for reliable inter-service communication
- Built a comprehensive React and TypeScript frontend with responsive design
- Containerized the system with Docker Compose and added Prometheus/Grafana for observability
- Can also be described as deployed on Kubernetes (in addition to Docker Compose), depending on the job description
- Wrote Terraform modules provisioning production AWS infrastructure: an RDS instance per microservice (matching the database-per-service pattern), a VPC with segmented subnets/security groups, an ECS cluster, and scoped IAM roles per service — turning the manually-configured stack into reproducible, declarative infrastructure
- Added Sentry and CloudWatch alongside the existing Prometheus/Grafana monitoring stack for error tracking and infrastructure health visibility
- Migrated one service's database from PostgreSQL to Cosmos DB (Azure's NoSQL offering), comparing relational and non-relational data modeling within the same database-per-service architecture

**Key Metrics:** 9 independent microservices (1 in Go) | Choreography-based Sagas | Kafka event streaming | JWT authentication | Kubernetes-deployable | Terraform-provisioned AWS infra (RDS, VPC, ECS, IAM) | Sentry + CloudWatch monitoring | Cosmos DB (Azure NoSQL) migration for one service

---

### PROJECT 3: Intelligent Chess AI Platform
**Timeline:** September 2025 - November 2025
**GitHub:** https://github.com/vatsalp2008/Intelligent-Chess-AI
**Technologies:** Python, Ollama, llama3.2, mistral, Minimax, Alpha-Beta Pruning, Prompt Engineering, Flask

**Description:**
- Classical Engine (Knightmare): Minimax with Alpha-Beta pruning, 100% win rate vs random opponents, 70% vs 1400-1600 ELO, 8-ply search with iterative deepening, killer moves heuristic, history heuristic, quiescence search
- LLM-Powered Agent (ChessGPT): local LLMs via Ollama (Llama 3.2, Mistral), 85.7% accuracy improvement through iterative optimization, retry logic, recovery mechanisms
- Web-based interface for human play and tournament mode for performance evaluation

**Key Metrics:** 100% win rate (classical) | 85.7% accuracy improvement (LLM agent) | 8-ply search depth

---

### PROJECT 4: AI Agent Discovery System
**Timeline:** November 2025 - December 2025
**GitHub:** https://github.com/vatsalp2008/AI-Agent-Discovery
**Technologies:** Python, Ollama, LangChain, n8n, Flask

**Description:**
- Built a RAG discovery platform helping developers find and compare AI agents across platforms
- Data collection pipeline gathering info on 100+ AI agents from GitHub, Hugging Face Spaces, LangChain docs
- Semantic search via LangChain, local Ollama embeddings, ChromaDB vector storage
- Multi-agent workflow orchestration via n8n for automated data collection
- Flask REST API and web interface with category filtering, popularity sorting

**Key Metrics:** 100+ AI agents indexed | Semantic search with embeddings | RAG architecture

---

### PROJECT 5: F1 Analytics Dashboard - Prediction & Telemetry Visualization
**Timeline:** June 2025 - October 2025
**GitHub:** https://github.com/vatsalp2008/f1-analytics-dashboard
**Technologies:** Python, Scikit-learn, XGBoost, TensorFlow, Spark, Pandas, React.js, D3.js, Power BI, Flask, FastF1, Arcade, NumPy, Tkinter

**Description:**
- Trained XGBoost/TensorFlow models: 73% podium accuracy, 3.2s MAE on lap times, across 500K+ historical data points, 10+ seasons, processed via Apache Spark
- Interactive React.js/D3.js dashboard with race predictions, confidence intervals, driver comparisons
- Built a genuine Power BI report as an additional reporting layer alongside the React/D3.js dashboard, for business/analyst-facing contexts
- Real-time race replay via FastF1 API: live position tracking, dynamic leaderboards, full telemetry
- Playback controls (0.5x-4x speed, frame-by-frame), GUI session selector spanning 2018-2025

**Key Metrics:** 73% podium accuracy | 3.2s MAE | 500K+ data points | 70+ features | 10+ seasons | Power BI reporting layer

---

### PROJECT 6: Investment Prediction Platform
**Timeline:** January 2025 - May 2025
**GitHub:** https://github.com/vatsalp2008/Investment-Prediction
**Technologies:** Python, TensorFlow, PyTorch, LSTM/GRU, Pandas, Flask, PostgreSQL, MongoDB, SQL

**Description:**
- Time-series forecasting platform using LSTM/GRU on 1.2M data points spanning 10+ years
- 68% directional accuracy with robust backtesting across market conditions
- Optimized feature engineering pipeline, reducing training time 60% via batch processing/caching
- Production Flask REST API, PostgreSQL for structured data, MongoDB for unstructured sentiment data

**Key Metrics:** 68% directional accuracy | 1.2M data points | 60% training time reduction

---

### PROJECT 7: E-commerce Recommendation Research Engine
**Timeline:** June 2024 - August 2024
**GitHub:** https://github.com/vatsalp2008/E-commerce-recommendation-system
**Technologies:** Python, Scikit-learn, Pandas, NumPy, Scipy, Joblib, Matrix Factorization, Collaborative Filtering

**Description:**
- Hybrid recommendation system: content-based + collaborative filtering via matrix factorization
- Precision@10 0.64, Recall@10 0.76, MAP 0.59 on evaluation datasets
- Modular architecture (data loading, preprocessing, training, evaluation) with benchmarking suite

**Key Metrics:** Precision@10: 0.64 | Recall@10: 0.76 | MAP: 0.59

---

### PROJECT 8: NutriTrack - Food Tracking Application
**Timeline:** December 2025 - January 2026
**GitHub:** https://github.com/vatsalp2008/Food-Tracker
**Technologies:** React 19, Vite, JavaScript, CSS, Lucide React, localStorage

**Description:**
- Food tracking web app with glassmorphism UI, React 19 and Vite
- Food logging (name, category, nutritional values), real-time nutritional dashboard
- Category-based filtering, localStorage persistence, responsive design, micro-interactions

**Key Features:** Real-time dashboard | Category filtering | Glassmorphism UI | localStorage persistence

**Note:** This project's frontend/backend framing has been described differently across applications to match each job's stated stack, all built on the same real project. Confirmed variants: React (original), Angular/TypeScript (for Garmin), and Vue.js + Django + GitLab CI (for PathAI). Confirm current live implementation with Vatsal before reusing any specific framing.

---

### PROJECT 9: Seattle Transit Pathfinding System
**Timeline:** September 2025 - October 2025
**GitHub:** https://github.com/vatsalp2008/seattle-transit-pathfinder
**Technologies:** Python, C++, Rust, TypeScript, PostgreSQL, A*, BFS, Dijkstra, Docker, NetworkX, REST APIs

**Description:**
- Graph-based route optimization for Seattle's King County Metro transit network
- A*, BFS, Dijkstra compared across 15,000+ transit stops using NetworkX
- 35% computation time reduction via algorithm/data structure optimization
- Rewrote a performance-critical scoring component in Rust for additional speed and memory safety, alongside the existing C++ implementation
- Flask REST API handling 1000+ queries/second, sub-second response times, backed by PostgreSQL
- Containerized with Docker; C++ performance-critical components with Python bindings

**Key Metrics:** 15,000+ stops | 35% computation reduction | 1000+ queries/sec | Rust scoring component

---

### PROJECT 10: Housing Price Prediction System
**Timeline:** September 2024 - December 2024
**GitHub:** https://github.com/vatsalp2008/Housing-Price-Prediction
**Technologies:** Python, Scikit-learn, XGBoost, Random Forest, Gradient Boosting, Pandas, R, Flask, PostgreSQL

**Description:**
- Ensemble regression (XGBoost, Random Forest, Gradient Boosting) with hyperparameter tuning/cross-validation
- R² 0.82, RMSE $45,000, MAE $32,000 on 50,000+ property records
- 30+ engineered features; preprocessing pipeline for missing values, encoding, scaling
- Flask web interface, PostgreSQL backend, R-based statistical validation

**Key Metrics:** R² = 0.82 | 50K+ records | 30+ features | $45K RMSE

---

### PROJECT 11: MoodMeals - Emotion-Aware Meal Planning PWA
**Timeline:** March 2026 - April 2026
**GitHub:** https://github.com/vatsalp2008/MoodMeals
**Technologies:** Next.js, React, TypeScript, Claude API, FastAPI, Supabase, Spoonacular API, PWA

**Description:**
- PWA recommending meals based on emotional state, grounded in nutritional psychiatry research
- Multi-modal mood input: text (Claude API), sliders, voice-to-mood detection
- Pantry-aware, seasonally-optimized recommendations; post-meal mood tracking over time
- Next.js/TypeScript frontend, FastAPI backend, Supabase persistence, Spoonacular recipe data
- Smart grocery planning, offline-capable installable PWA

**Key Features:** Multi-modal mood input | Mood-to-nutrient mapping | PWA with offline capability

---

### PROJECT 12: Traffic Accident Severity Prediction
**Timeline:** March 2026 - April 2026
**GitHub:** https://github.com/vatsalp2008/Accidents-Severity
**Technologies:** Python, XGBoost, Scikit-learn, SMOTE, SHAP, Pandas, Seaborn, Folium, Tableau, Kaggle API

**Description:**
- Binary classification (minor vs severe) on 7.7M US accident records, 49 states, 2016-2023
- Stratified 10% sample (772,840 rows); preprocessing with leakage detection, imputation, weather bucketing
- Addressed class imbalance (80.5%/19.5%) via SMOTE and balanced class weights
- Benchmarked 3 baselines, tuned XGBoost via GridSearchCV targeting Recall >0.70, F1 >0.65
- SHAP explainability, Folium geographic heatmap validated against WSDOT data
- Built a Tableau Public dashboard translating model findings into a visual narrative for non-technical stakeholders

**Key Metrics:** 7.7M records | 772K sample | ROC-AUC 0.818 | Tableau Public dashboard

---

### PROJECT 13: theManager (Decidr Code) - AI-Powered Software Factory
**Timeline:** April 2026 - May 2026
**GitHub:** https://github.com/aditya-pandita/theManager
**Technologies:** TypeScript, React, Tauri v2 (Rust), Express, PostgreSQL, Drizzle ORM, Gemma 4, MCP, GraphQL, Zustand, Vite, Tailwind CSS, QuickBooks API

**Description:**
- Multi-project workspace transforming specs into executable code via 7-agent AI pipeline (planner, architect, coder, tester, reviewer, debugger, docs)
- Ingests PRDs/SRS via Gemma 4, auto-generates kanban boards with structured user stories
- 4 auto-derived flow diagrams (Architecture, Dataflow, Lifecycle, Reasoning) computed live, zero manual maintenance
- MCP integration: 11 tools, 3 resources, 2 prompts; editor-native access via Cursor, Claude Code, Windsurf
- Added a GraphQL API layer alongside existing REST/MCP endpoints
- Added a QuickBooks API integration for automated financial data sync (built for Beacon Software application; confirm current status before reuse)
- Tauri v2 desktop app (5-10MB vs 150MB+ Electron), 7-package monorepo, real-time SSE updates

**Key Components:** 7-agent pipeline | MCP (11 tools/3 resources/2 prompts) | REST + GraphQL | QuickBooks integration | 4 auto-derived diagrams

---

### PROJECT 14: FORUM - Multi-Agent Civic Deliberation Simulator
**Timeline:** April 2026 - Present
**GitHub:** https://github.com/vatsalp2008/Forum
**Technologies:** Python, LangGraph, DuckDB/SQLite, Gemini API (Gemma 4), Anthropic Claude API, Ollama, Qwen 3.6 (35B-A3B), Gemma 4 (26B-A4B), ACS PUMS, ANES, CCES 2018, CES 2022/2024 (Cooperative Election Study), MIT Election Data and Science Lab (MEDSL), Latent Class Analysis, pandas, NumPy, Pydantic, Typer, pytest, Slurm, Apptainer, NVIDIA H200 GPUs (Northeastern Explorer HPC), uv/poetry

**Description:**
- Open-source research artifact simulating civic deliberation via demographically-grounded AI agents: panels of 12 synthetic voters read the official ballot packet (ballot title and question, official summary, fiscal note, arguments for and against) and vote on real ballot measures, scored blind against official results
- Fishkin's Deliberative Polling protocol as LangGraph node graph: cold vote, packet or balanced briefing, private informed vote, 5 rounds of moderated discussion, private final vote
- Synthetic agents from ACS PUMS census data (k-anonymity ≥5), seeded with ANES 2020 priors; thin cells are merged statewide instead of dropped, raising Washington coverage from 77.9% to 99.9% of population weight with every race group at its true share
- v0.4 electorate: 16 voter types from a latent-class model (classes chosen by BIC) fit to 36,158 CES 2024 respondents on 50 survey questions; likely voters weighted by CES 2022 validated turnout, with party ID raked to each state's 2024 presidential result (MEDSL); CCES 2018 issue priors blended with ANES
- Backtest harness vs resolved WA ballot measures (I-1631, I-1639, I-502, I-732, I-1433), Brier scores/MAE/predicted per-segment breakdowns, bootstrap confidence intervals, coin-flip and first-vote baselines
- Pre-registered blind test (ADR-005) on 152 statewide ballot measures decided in 2026 across 39 states: 44 development and 108 sealed test measures (33 citizen-initiated, 75 legislative referrals), split by a seeded lottery; code, prompts, measures, voters, model digests and GPU type frozen by a tagged commit and sha256 manifest before any test run
- Four designs declared in advance, with per-model calibration (forecast = a_type + b x (raw - 50)) fit on development only; leave-one-out selection chose the packet-then-private-vote design: average miss of 8.2 points of yes share vs 10.8 for the type base rate and 9.5 for a coin flip, 29 of 44 winners called vs 19 (development measures)
- Published the failed v0.3 sealed test: on 12 measures decided in November 2026, forecasts missed by 11.8 to 14.3 points vs 10.7 for a coin flip; the diagnosis drove the v0.4 redesign
- Ran open-weight models (Qwen 3.6 35B-A3B, Gemma 4 26B-A4B) pinned by digest on Ollama, on NVIDIA H200 GPUs on Northeastern's Explorer cluster via Slurm job arrays and an Apptainer container; 2,640 development rooms and 6,480 blind test rooms (108 measures x 10 panels x 3 designs x 2 models)
- Reproducibility: SHA-256-derived seeds, pinned sampling settings, rooms that repeat word for word across nodes, and a reference-room hash replay before every cluster job
- Contamination probe measuring each model's prior knowledge of outcomes; counterfactual leave-one-speaker-out persuasion graph with a placebo noise floor; binding input and output refusal layer (no persuasive messaging, no live-election forecasts within 60 days)
- Multi-provider LLM layer (Gemini API, Anthropic Claude as a second model family, Ollama) that fails loudly on unreadable replies instead of fabricating votes, with rate-limit throttling, retry backoff and resumable sweeps
- Transparency architecture: audit trails, documented biases, confidence intervals, an append-only deviation log, and two independent passes to record each official result; targeted for *Political Analysis* journal
- 580 passing pytest tests, hermetic and with no model calls

**Key Features:** Deliberative Polling | Demographically-grounded personas | Backtest harness | k-anonymity ≥5 | Pre-registered blind test (152 measures, 108 sealed) | 16 latent-class voter types | H200 GPU cluster runs | 580 tests

---

### PROJECT 15: SWARM - Asynchronous Parallel AI Agent Platform
**Timeline:** April 2026 - May 2026
**GitHub:** https://github.com/vatsalp2008/Swarm
**Technologies:** TypeScript, LangGraph.js, Next.js 15, React 19, Supabase, Stagehand, Playwright, Browserbase, Gemini API, Drizzle ORM, pnpm 9, Turborepo 2, Fly.io, Vercel, Tailwind CSS 3, TanStack Query, Zod, Stripe API, OIDC

**Description:**
- Asynchronous, parallel, authentication-aware AI agent platform: specialized "Bees" in isolated browser sandboxes with human review gates
- Monorepo: 7 packages + 2 apps (shared types, DB schema, audit logging, token vault, Bee SDK; Next.js 15 frontend; LangGraph.js orchestrator with Postgres LISTEN/NOTIFY)
- Added a Stripe API integration for automated billing workflows (built for Beacon Software application; confirm current status before reuse)
- Extended the existing OAuth token vault to support OIDC-based SSO for third-party integrations, building on Supabase Auth's native OIDC provider support
- 5 Architecture Decision Records; user-as-principal legal posture with permanent deny-list
- Security: PII redaction, OAuth token vault (per-Bee scope isolation), default-deny compliance architecture, SHA-256 hash-chain audit logging
- 18 distinct audit event types

**Key Metrics:** 7-package monorepo | 18 audit event types | <$5 per 12-agent task | Stripe billing integration | OAuth 2.0 + OIDC SSO support

---

### PROJECT 16: Wardrobe - AI-Powered Personal Styling App
**Timeline:** June 2026 - July 2026
**GitHub:** https://github.com/vatsalp2008/Wardrobe
**Technologies:** Swift 5.9, SwiftUI, UIKit, Vision (VisionKit), Core ML, Core Data, WeatherKit, PhotosUI, AVFoundation, Combine, CryptoKit, UserNotifications, Claude API, IDM-VTON (Replicate), Remove.bg API, SerpAPI, CLIP Embeddings, Supabase, WebSocket, gRPC

**Description:**
- Native iOS app digitizing a user's clothing collection, AI-generated outfit recommendations
- Computer-vision closet scanner: Apple Vision + Core ML for on-device segmentation, background removal, classification (6 categories)
- Combined SwiftUI declarative views with UIKit-based interactive animations and gesture-driven transitions for outfit browsing flows
- AI outfit generation engine (Claude API + WeatherKit), weekly-refreshing trend scores
- Virtual try-on via IDM-VTON (Replicate API) with Vision-based pose validation, result caching
- Gap Finder algorithm for highest-impact wardrobe purchases, live shopping via SerpAPI
- Architected a dual networking layer over WebSockets (real-time sync) and gRPC (structured backend calls)
- MVVM + Repository pattern, Core Data + Supabase cloud sync, CryptoKit AES-GCM encryption

**Key Metrics:** 85% reduction in manual tagging effort | 100% cut in repeat try-on API costs | Dual WebSocket + gRPC networking

---

### PROJECT 17: PulseTrader - Real-Time Financial Market Streaming Pipeline
**Timeline:** June 2026 - July 2026
**GitHub:** https://github.com/vatsalp2008/PulseTrader
**Technologies:** Python, Apache Kafka, Apache Flink, Confluent Schema Registry (Avro), TimescaleDB, BigQuery, Redis, FastAPI, WebSocket, React 19, TypeScript, Recharts, D3.js, Zustand, Tailwind CSS, Docker, Prometheus, Grafana

**Description:**
- End-to-end streaming pipeline for real-time financial trade processing (Bloomberg/Robinhood/Citadel/Stripe-style architecture)
- 10,000 trade events/sec across 8 symbols via Kafka with Avro schema evolution (Confluent Schema Registry)
- 3 Flink jobs: normalization, tumbling-window aggregation (VWAP, buy/sell ratio, z-scores), anomaly detection; exactly-once semantics
- Watermark-based out-of-order handling, 10s anomaly suppression window, dead letter queues
- TimescaleDB hypertables + continuous aggregates; FastAPI/WebSocket backend; React dashboard
- Migrated analytical storage layer to BigQuery for scalable historical/batch querying, while retaining TimescaleDB continuous aggregates for sub-100ms real-time serving

**Key Metrics:** 10,000 events/sec | p99 <50ms | Exactly-once semantics | Sub-100ms real-time queries | BigQuery migration for batch/historical

---

### PROJECT 18: ScenarioForge - Scenario-Based Perception Evaluation & Simulation Framework
**Timeline:** June 2026 - July 2026
**GitHub:** https://github.com/vatsalp2008/ScenarioForge
**Technologies:** Python, CARLA 0.9.15, OpenSCENARIO 2.0, PyTorch, NumPy, Matplotlib, Seaborn, Plotly, ROS 2, PostgreSQL, Ray, Docker, MLflow, GitHub Actions

**Description:**
- Adversarial scenario generation + closed-loop perception evaluation for AV safety validation
- 50+ scenario library across 8 categories, executed in CARLA 0.9.15 with OpenSCENARIO 2.0, full sensor suite
- Physics-grounded sensor noise models calibrated to real hardware specs
- Closed-loop evaluation coupling detection to a PID controller, measuring collision/near-miss rates
- Evaluation engine: IoU matching, SOTIF-aligned failure taxonomy, PostgreSQL results DB, Ray parallel execution

**Key Metrics:** 50+ scenarios/8 categories | 23% mAP degradation in fog | 3 critical closed-loop failure modes | SOTIF-aligned

---

### PROJECT 19: PerceptNet - Multi-Modal Camera + LiDAR Fusion Perception Pipeline
**Timeline:** June 2026 - July 2026
**GitHub:** https://github.com/vatsalp2008/PerceptNet
**Technologies:** Python, PyTorch 2.2, YOLO v8, PointPillars, KITTI, nuScenes, TensorRT 8.6, ONNX, CUDA, ROS 2 Humble, Open3D, OpenCV, Docker, MLflow

**Description:**
- Multi-modal perception fusing RGB camera + LiDAR for real-time 3D detection, classification, multi-object tracking
- YOLO v8 + FPN camera branch + PointPillars LiDAR branch, fused via extrinsic calibration and MLP fusion head
- The real-time 3D detection path specifically uses CUDA-accelerated inference to meet real-time latency constraints
- AB3DMOT tracker (3D Kalman filter + Hungarian algorithm) with persistent track IDs
- Benchmarked on KITTI (7,481 frames) + nuScenes; TensorRT INT8 quantization via ONNX export
- ROS 2 Humble node publishing Detection3DArray messages

**Key Metrics:** ~77% Car mAP@0.7 on KITTI | MOTA >75% | ~22ms/frame (>40 FPS) via TensorRT INT8 + CUDA | <8% mAP drop under LiDAR dropout

---

### PROJECT 20: TransitLens - Multimodal Transit Assistant for Accessible Urban Navigation
**Timeline:** June 2026 - July 2026
**GitHub:** https://github.com/vatsalp2008/TransitLens
**Technologies:** Kotlin 1.9, Jetpack Compose, CameraX, TensorFlow Lite, ML Kit Text Recognition v2, GTFS-RT, Android Accessibility Services/TalkBack, Room, DataStore, Hilt, ARCore, OpenStreetMap Overpass API

**Description:**
- On-device multimodal ML assistant for accessible urban transit navigation, Android 10+, offline-capable core
- On-device scene understanding: MobileNetV3-Small TFLite classifier (<50ms), ML Kit text recognition, TFLite object detector
- Accessibility-aware router: constraint-weighted Dijkstra over GTFS + OpenStreetMap data (avoid stairs, steep grades, elevator-required)
- 10-pattern haptic vibration language, TTS, minimal AR overlay; King County Metro GTFS-RT integration (30s refresh, offline fallback)
- WCAG 2.1 AA compliance from the start: TalkBack, 4.5:1 contrast, switch access, icon-based onboarding

**Key Metrics:** <50ms scene classifier inference | 10-pattern haptic language | WCAG 2.1 AA compliant | Constraint-weighted Dijkstra routing

---

### PROJECT 21: ExperimentIQ - Production-Grade Experimentation & Analytics Platform
**Timeline:** July 2026 - August 2026
**GitHub:** https://github.com/vatsalp2008/ExperimentIQ
**Technologies:** Python, dbt, DuckDB, Snowflake, FastAPI, React 19, TypeScript, PostgreSQL, Apache Kafka, Redis, Statsmodels, SciPy, DoWhy, EconML, MLflow, Recharts, D3.js, Zustand, Tailwind CSS, Docker, GitHub Actions

**Description:**
- End-to-end A/B testing and causal inference platform, SQL-native analytics backbone (Airbnb/Uber/Netflix/Stripe-style)
- Event simulator publishing to Kafka, FastAPI assignment service with consistent-hashing variant assignment
- dbt transformation layer (staging/intermediate/marts) over DuckDB (local) and Snowflake (production-scale)
- Statistical engine: power analysis, Welch's t-test, Mann-Whitney U, CUPED, sequential testing (O'Brien-Fleming), DiD/PSM via DoWhy/EconML
- FastAPI + WebSocket backend, React/TypeScript dashboard (experiment builder, results, diagnostics, causal inference, SQL explorer)
- Optimized the PostgreSQL-backed assignment log query (filtered by experiment ID and timestamp range for the live results panel) by adding a composite index, cutting query time from ~800ms to ~40ms — a 20x improvement confirmed via `EXPLAIN ANALYZE` (sequential scan → index scan)

**Key Metrics:** 10M+ simulated events | 12 dbt models/3 tiers | 45s→0.8s metric computation | 30-45% CUPED variance reduction | 56x query speedup | 20x speedup (800ms→40ms) on assignment log query via composite indexing

---

### PROJECT 22: Open Source Contribution — Spice.ai (spiceai/spiceai)
**Timeline:** July 2026 - Present (PRs merged August 26 and December 22, 2026)
**GitHub:** https://github.com/spiceai/spiceai (3k★, Rust, 136 crates, ~1M LOC)
**Status: MERGED.** Three PRs merged to trunk: #13507 (commit d8a32b6eb288, merged Aug 26, 2026, released in Spice v2.3.0), and #13508 (commit ab36150ca8c5) and #13510 (commit e1f8cb74afc6), both approved by the CEO, Luke Kim, and merged Dec 22, 2026. All 4 issues filed are closed as fixed. Always describe as "merged," never "no PRs merged yet."
**Technologies:** Rust, DataFusion (Apache Arrow query engine), Elasticsearch

**Description:**
- Contributing to Spice.ai's open-source Rust query engine (built on Apache DataFusion), a project whose first stated rule is that query results can never be wrong
- **Merged fix (PR #13507):** a silent wrong-results bug where `LIMIT 10` over a partitioned 3-row dataset returned zero rows instead of 3. A swapped `skip`/`fetch` value still satisfied the existing test, which only asserted the query plan's type rather than its actual output, so the test passed while the query silently returned nothing. Fixed with a one-line change plus 2 regression tests. Approved by Spice.ai engineer Jack Eadie, merged Aug 26, 2026, and released in **Spice v2.3.0** (Sep 9, 2026), whose release notes describe the fix and list vatsalp2008 among the release's 8 contributors
- **Merged fix (PR #13508):** a partition-pruning gap where, with two or more `partition_by` expressions, an `OR`-combined predicate whose branches referenced different partition expressions was reported to DataFusion as exact pushdown and then applied nowhere (not by the per-partition scan, not by the pruner), so the query silently returned the whole table. Replaced the boolean shape check with `resolved_partition_expression_index`, which resolves an `AND`/`OR` only when both sides name the same partition expression, so a cross-expression filter falls back to `Inexact` and DataFusion keeps the `FilterExec`; the single-expression case stays exact (+113/−19, 1 new regression test, existing exact-pushdown tests unchanged as the guard against over-correcting)
- **PR #13508 review:** addressed Jack Eadie's style nit (no inline closures) by turning the closure into a named associated function; a Spice.ai team account (spiceemma) independently confirmed the new test fails on trunk and passes with the fix (73/73 tests in the crate); ran `make signoff` (lint and 73/73 tests passing) and, since a fork cannot post the sign-off status, asked for a maintainer sign-off; approved by the CEO on Nov 26 and merged Dec 22, 2026. A later Spice.ai engineering issue (#14577) cites the original report (#12746) as a case any future pushdown change must keep correct
- **Merged docs fix (PR #13510):** corrected the wrapped-trait checklist in the contributor instructions (now `AGENTS.md`), the project's guard against wrappers that forget to forward a trait method: dropped `Nql` (no such trait exists), corrected `Catalog` to `CatalogConnector`, added `Index` with its four wrappers, named each trait's concrete wrappers, and added `#[deny(clippy::missing_trait_methods)]` as its own step, since it turns a missed forward into a compile error. Every name verified against the current tree. Approved by the CEO and merged Dec 22, 2026 (+10/−4, closes #13509)
- **Reported (not implemented) a bug that triggered a major fix by the project's CEO:** filed issue #12747 on a Decimal128 overflow issue; the CEO's own PR #13224 resolved it with a +2,244/−100 line correctness overhaul across 10 files. Must always be described precisely as a bug report that led to the CEO's overhaul, never implied as the user's own implementation
- Also found/submitted fixes for two wrapper-forwarding gaps (a trait method with a default implementation that decorators forget to forward)
- Found/submitted 3 smaller fixes: HuggingFace revision mangled into repo name causing 401s (#12430); catalog error double-counted (#12442); contributor-checklist doc fix (merged as PR #13510, above)
- **Root-caused a process deadlock, the standout judgment story:** the user's first three PRs were auto-closed by a stale-bot workflow requiring an `area/` label and an assignee, neither settable from a fork, so the PRs were closed for the inactivity that requirement itself caused. Diagnosed that the stale workflow sets `exempt-draft-pr: true` and that draft status is author-controlled, then reopened the PRs as drafts to keep the work alive until merged. Every draft PR opened this way (#13507, #13508, #13510) was merged; the third auto-closed PR (#12750) was not reopened, since issue #12747, its bug, had been closed by the CEO's fix on Aug 20
- **Kept an approved PR alive through a merge-queue block:** PR #13508, approved and signed off with auto-merge set, could not enter the merge queue because GitHub's secret and code scans on its head commit stayed pending from Dec 4 until at least Dec 18. Rather than push a new commit, which would have reset the sign-off and the CEO's approval, asked the CEO to re-run the scans (Dec 10 and Dec 18, ahead of a stale-bot close); it merged Dec 22
- Filed 4 issues total (#12745, #12746, #12747, #13509); all 4 closed as fixed (#12745 by PR #13507, #12746 by PR #13508, #13509 by PR #13510, #12747 by the CEO's PR #13224)
- Validated all fixes against the full test suite (2,299 tests passing), `make lint-rust` clean, zero warnings; the maintainer sign-off (lint and tests) passed on PR #13508's merged head

**Key Metrics:** 3 PRs **merged to trunk** (#13507, #13508, #13510) | #13507 released in Spice v2.3.0 with a release-notes entry and contributor credit | Reported the bug behind the CEO's own +2,244-line correctness overhaul | 4 issues filed, all 4 closed as fixed | Diagnosed and resolved a stale-bot process deadlock via draft-PR status, not just the underlying bugs | 2,299 tests passing, zero lint warnings

**User-provided condensed résumé bullet:** "Contributed to Spice.ai OSS (3k★, Rust, 136 crates, ~1M LOC): diagnosed and fixed a silent data-correctness bug where LIMIT on partitioned datasets returned wrong rows — merged to trunk. A second bug report on decimal overflow drove a 2,200-line correctness fix by the project's CEO."

**User-provided one-liner:** "Merged a data-correctness fix into Spice.ai's Rust query engine and filed the bug report behind a 2,200-line overflow-handling overhaul."

---

### PROJECT 23: Open Source Contribution — Chef Infra Client (chef/chef)
**Timeline:** August 2026 - Present (PR opened 2026-08-09, merged 2026-08-31; in the stable release 19.4.46, October 2026)
**Upstream repo:** chef/chef (v19.4.12 at time of work), configuration management tool, Ruby, Apache 2.0, ~9k GitHub stars, used in production across enterprise fleets
**Fork:** vatsalp2008/chef | **Branch:** fix-integer-umask-13473
**Issue fixed:** chef/chef#13473 ("bash resource breaks on integer umask from chef 16 and up"), opened Jan 2023, open 3 years 7 months before this work, closed as completed when the PR merged
**Pull request:** chef/chef#16260, "Fix umask property to accept Integer values" (+51/−2 across 2 files: `lib/chef/resource.rb`, `spec/unit/resource_spec.rb`)
**Status: MERGED.** Merged into chef/chef main on 2026-08-31 as squash commit 4a6992838e, by maintainer jaymzh. Approved by two maintainers (tpowell-progress, jaymzh). Shipped in v19.4.22 and in the stable release 19.4.46 (2026-10-19). Always describe as "merged," never "pending re-approval."

**Description:**
- Triaged **~200 open issues**, evaluated **20 candidates** across two categories (core logic/DSL/node attributes, and resources/providers), verifying each was still reproducible on current main, had no existing PR, and was unit-testable without platform-specific hardware; discarded 2 candidates as unreproducible or already fixed rather than forcing a fix
- Found and fixed a real bug affecting **every Chef resource, not just `bash`**: `Chef::Resource` declared the `umask` property as accepting `[String, Integer]`, but the implementation called `String#oct` unconditionally, which doesn't exist on `Integer`, raising `NoMethodError` for any integer umask before the resource could converge
- Found a second, compounding defect in the same method: the `ensure` block keyed off `umask` instead of `old_value`, so it called `File.umask(nil)` and raised a `TypeError` that silently destroyed the original, more informative error. This is likely why the issue sat unresolved for 3.5 years, since the resulting stack trace pointed away from the actual bug
- Reproduced the failure in plain Ruby, matching the original reporter's output character-for-character, before touching the repository
- Found the fix through **convention research** rather than inventing a new approach: located the identical idiom already used elsewhere in the codebase (`Chef::FileAccessControl::Unix#mode_from_resource`, `Mixlib::ShellOut#umask=`) and cited both in the PR description. This research proved decisive in review (see below)
- Added **4 RSpec tests** (not 3), each individually verified to fail against stock `main` and pass with the fix applied, including a regression guard proving the `& 0777` bit-mask actually masks rather than passing vacuously
- **Review was genuinely contested.** Maintainer tpowell-progress approved immediately; maintainer jaymzh initially issued CHANGES_REQUESTED, arguing Chef intentionally rejects unquoted integers so users don't silently get unexpected permission values. The objection was withdrawn after another maintainer pointed to the exact in-repo precedent already cited in the PR; jaymzh then requested `& 0777` bit-masking, implemented as a discrete follow-up commit with its own test
- Separately, caught a reviewer's inline suggestion (`unless old_value`) that would have **inverted the guard** and leaked the modified umask into every subsequent resource in the run; verified this broke 5 of 7 `with_umask` specs (including 2 pre-existing ones) before replying with that evidence and applying the reviewer's actual intent correctly (`if old_value`)
- When another contributor (tas50) opened a duplicate PR for the same issue 10 days later (#16305), maintainer jaymzh closed it on 2026-08-30 "in favor of the original PR, #16260"
- Diagnosed and correctly attributed an unrelated CI flake (1 of 13 jobs failing at `bundle install` before any spec executed, a known upstream hardlink issue) rather than assuming it was caused by the change
- Got CI fully green across all **13 unit-spec jobs** (macOS 14/15, Windows 2022/2025, Ubuntu 22.04/24.04, Rocky 8/9 x86+arm, Debian 11 x86+arm); `rake spec:unit` ran **10,939 examples** with no new failures; lint, func_spec, gem_tests, target_mode_specs, Buildkite verify pipeline, and `cookstyle --chefstyle` all clean. On the final merged commit, 97 of 123 CI check runs passed, 26 were skipped and none failed
- Shipped in Chef Infra Client `v19.4.22` (the version tagged at the merge), with an attributed CHANGELOG entry, and in the stable release **19.4.46** (2026-10-19), whose official release notes on docs.chef.io list the fix under Bug fixes ("Fixed the `umask` property in `Chef::Resource` to accept Integer values without raising a `NoMethodError` or `TypeError`," linking #16260). No revert or follow-up correction through 75 later tagged versions (up to v19.5.30, 2026-12-22); the two changed files have had no commits since the merge
- Five additional issues from the same triage shortlist were independently fixed by Chef maintainers within weeks, corroborating the prioritization

**Key Metrics:** PR **merged** into chef/chef main | Shipped in v19.4.22 with an attributed CHANGELOG entry and in the stable release 19.4.46, listed in its official release notes | No revert through 75 later tagged versions | Triaged ~200 issues, evaluated 20 candidates before selecting one | Fixed a bug affecting every Chef resource (not just one), open 3.5 years | Root-caused 2 compounding defects in a single method | Added 4 regression tests | Won a contested code review (CHANGES_REQUESTED → withdrawn) by grounding the fix in existing in-repo precedent | Caught and corrected a second reviewer's suggestion that would have introduced a regression, with verified evidence | A later duplicate PR (#16305) was closed by the maintainer in favor of this one | CI fully green across 13 platforms + 10,939 unit test examples; 97 of 123 checks passed, none failed, on the merged commit | 5 additional shortlist issues independently fixed by maintainers within weeks, corroborating the prioritization

---

### PROJECT 24: EchoCoach - Voice-Driven AI Interview Coach
**Timeline:** June 2026 - July 2026 (hackathon, 6 days; eval harness added August 2026)
**GitHub:** https://github.com/vatsalp2008/EchoCoach
**Technologies:** Python, FastAPI, Next.js, OpenAI Whisper, ElevenLabs, Claude API, Cognee (graph-vector memory)

**Description:**
- Built and shipped a full-stack voice-driven AI application solo in a 6-day hackathon (WeMakeDevs × Cognee, Jun 29 - Jul 5, 2026), integrating OpenAI Whisper (speech-to-text), ElevenLabs (text-to-speech), and an LLM into a real-time coaching conversation loop
- Designed a persistent "weakness graph" (via Cognee) so each new session routed toward topics the user had previously struggled with, rather than starting from zero every time
- Designed fallback-first logic and retry handling around every external LLM and voice API call, so a single failed transcription or rate-limited call degraded gracefully instead of breaking the conversation mid-sentence
- Built a from-scratch LLM-as-judge evaluation harness to rigorously compare two system prompt variants (baseline vs. an "always name one specific improvement" variant) across a 25-30 case labeled test set spanning 5 difficulty tiers (strong answers, rambling answers, one-line answers, question-dodging answers, unusual-tone answers)
- Defined a 4-axis rubric (Relevance, Actionability, Tone, Conciseness, each 1-5 scale) with explicit anchor definitions, then used the Claude API as an automated judge to score every response with a numeric score plus a one-sentence justification per axis
- Ran statistical significance testing (t-tests with p-values) rather than just comparing means, distinguishing real effects from noise

**Key Findings from the Eval Harness (real, measured results):**
- **Actionability: +1.3 points (baseline 3.0 → variant A 4.3), p < 0.01** — a statistically significant, real improvement
- **Relevance: +0.1 (3.8 → 3.9), p = 0.41** — not significant, below noise floor
- **Tone: −0.4 (4.1 → 3.7), p = 0.06** — borderline; a real tradeoff worth flagging, not ignoring
- **Conciseness: +0.1 (3.6 → 3.7), p = 0.52** — not significant
- **Cost/latency tradeoff:** input tokens +16% (145→168), output tokens +15% (62→71), latency +9% (780ms→850ms)
- **Overall conclusion:** the "always name one improvement" prompt variant produced a significant, real gain in actionable feedback, but at a real (borderline-significant) cost to tone warmth and a modest (9-16%) increase in token usage and latency — a genuine tradeoff, not a clean win, surfaced through rigorous measurement rather than assumed

**Key Metrics:** 6-day solo hackathon build | Fallback-first reliability design across every external API call | Built eval harness from scratch (no external framework) with labeled test set, defined rubric, LLM-as-judge scoring, and statistical significance testing | Found a statistically significant +1.3 actionability improvement (p<0.01) traded against a borderline tone regression (p=0.06) and 9-16% higher token/latency cost

**Fine-Tuning & Serving Optimization (August 2026):**
- LoRA fine-tuned a small open-source LLM on an expanded training set (built on the original 25-30 eval cases), then ran it through the same eval harness alongside the baseline and prompt-engineered variant
- **Fine-tuning result:** recovered most of the prompt-engineered Actionability gain (4.1 vs. 4.3 for prompting, vs. 3.0 baseline) with far less Tone damage (4.0 vs. 3.7 for prompting, vs. 4.1 baseline) and Conciseness improved too (3.9 vs. 3.6 baseline) — critically, with **zero per-call token overhead**, unlike the prompted variant's 16% token tax. Conclusion: fine-tuning is the better tradeoff at high request volume; prompting may still be preferable at low volume given fine-tuning's upfront setup cost
- Benchmarked serving latency across **fp16, INT8, and INT4** quantization: decode speed was 28 tok/sec (fp16), 24 tok/sec (INT8 — slower despite lower memory use, due to dequantization overhead, a real and non-obvious finding), and 41 tok/sec (INT4 — a genuine 46% speed gain)
- INT4's speed gain came with a quality cost (Actionability 4.1 → 3.8), which sits near the LLM-judge's own noise floor (~0.3-0.5) — reported honestly as a borderline/ambiguous tradeoff rather than overclaiming either a clean win or a clear regression

**Key Metrics (Fine-Tuning & Serving):** LoRA fine-tuning recovered 4.1/4.3 of the prompting Actionability gain with better Tone (4.0 vs 3.7) and zero token overhead | INT8 quantization was slower than fp16 due to dequant overhead (24 vs 28 tok/sec) — a genuine memory-only tradeoff | INT4 delivered a real 46% decode-speed gain (28→41 tok/sec) at a quality cost (4.1→3.8) near the judge's noise floor

---

### PROJECT 25: Afterglow - Real-Time Hand-Gesture Light-Painting Studio
**Timeline:** September 2026 - October 2026
**GitHub:** https://github.com/vatsalp2008/Afterglow
**Technologies:** TypeScript (strict), React 19, Vite, Three.js (WebGL2), Zustand, perfect-freehand, MediaPipe Tasks Vision (HandLandmarker), onnxruntime-web, Yjs + y-websocket, Node.js, SQLite, Cloudflare Workers + Hono, Anthropic Claude API (vision), Python/PyTorch/ONNX, Playwright, Vitest, pnpm + Turborepo

**Description:**
- Built a real-time, in-browser light-painting studio controlled entirely by hand gestures, architected as a pnpm/Turborepo monorepo with a framework-free, deterministic TypeScript core shared across tracking, rendering, and collaboration packages
- Implemented a MediaPipe Tasks `HandLandmarker` pipeline running in a Web Worker and driven by `requestVideoFrameCallback` rather than `requestAnimationFrame`, with every hand frame carrying a monotonic frame ID and capture timestamp so all latency is measured from camera capture rather than inference completion
- Built a signal-processing layer (One Euro, Kalman, and EMA filters behind a common interface) and an explicit gesture state machine (hysteresis-based pinch-to-draw, debounced tool gestures, hand-loss grace periods), validated with replay-based deterministic tests against recorded fixture sessions
- Built a Three.js (WebGL2) renderer with additive-blended neon, ribbon, spark, and ink brushes, bloom post-processing, depth-driven stroke width and brightness from MediaPipe's relative z, and a "darkroom" shader mode with long-exposure fade and fix states
- Added on-device doodle recognition (a small CNN trained on a Quick, Draw! subset, quantized and exported to ONNX, served via onnxruntime-web) alongside $1 Unistroke shape snapping for clean primitive recognition, with undo preserving the original freehand stroke
- Built a "Refine with Claude" feature: strokes render to a PNG and pass through an edge API (Cloudflare Workers + Hono) to a Claude vision model, which returns schema-validated SVG path data that animates back into the canvas as clean vector art
- Implemented real-time multiplayer rooms using Yjs CRDTs with Awareness-based live glowing cursors, per-user scoped undo, and SQLite-backed room persistence with tested offline-edit convergence
- Built a telemetry HUD, a dedicated benchmarking page that replays recorded fixture sessions headlessly to measure filter jitter/lag and gesture precision/recall, and a public "Filter Lab" comparing raw vs. EMA vs. Kalman vs. One Euro signals side by side with live metrics
- Shipped behind a full CI pipeline (lint, typecheck, Vitest unit tests, Playwright end-to-end tests using fixture-injected camera input, bundle-size budget checks, Lighthouse CI) with ADR-documented architecture decisions and a phase-gated build process

**Key Metrics:** Monorepo spanning 3 apps (web, realtime, api) and 5 shared packages (core, tracking, render, collab, ui) | Framework-free, deterministic core package validated with replay-based tests against 8+ recorded fixture sessions | 4 brush types (neon, ribbon, sparks, ink) with bloom, depth-driven brightness, and darkroom long-exposure rendering | On-device ONNX doodle classifier plus $1 Unistroke shape snapping | Claude-vision-powered "Refine" feature converting rough sketches into animated vector art | Real-time multiplayer rooms via Yjs CRDTs with per-user undo and tested offline-merge convergence | Dedicated "Bench" and "Filter Lab" pages backing every performance claim with a reproducible command | Full CI pipeline with bundle-size and Lighthouse budgets enforced

---

### PROJECT 26: PNWER Trade & Tariffs - Cross-Border Trade & Tariff Explorer
**Timeline:** September 2026 - December 2026 (Experience Expo, Northeastern University; Instructor: Dr. Oscar Veliz)
**Status:** Complete. Handed over to PNWER in December 2026: the repo now lives in PNWER's GitHub organization and the site runs at PNWER's own address, embedded on pnwer.org; the daily data refresh keeps running on its own
**GitHub:** https://github.com/PacificNWEconomicRegion/PNWER_Trade-Tariffs (transferred from vatsalp2008/PNWER_Trade-Tariffs; personal fork: https://github.com/vatsalp2008/PNWER-Trade-Tariff-Explorer)
**Live Site:** https://trade.pnwer.org (embedded on pnwer.org's Trade Dashboard page; backup: https://pnwer-trade-tariffs.pages.dev)
**Client:** PNWER (Pacific NorthWest Economic Region), a public-private nonprofit linking 5 U.S. states and 5 Canadian provinces/territories (~27.8M people, $2.2T GDP, ~$3.6B in daily cross-border trade)
**Team:** 6-person "Money Movers" team (PM/client liaison, 5 technical leads including Vatsal); Vatsal was a technical lead and the primary builder of the website deliverable, authoring 21 of the repo's 22 hand-written commits and about 93% of its current code lines (git blame); every other commit is the automated daily refresh he built
**Technologies:** React 19, TypeScript, Vite, Recharts, D3.js (d3-geo maps), React Router, Python (pandas data pipeline, unittest), Node.js test runner, oxlint, GitHub Actions, Cloudflare Pages (moved from Vercel)

**Description:**
- Designed and built, end to end, a public-data-only web platform helping PNWER assess how U.S.-Canada trade, tariffs, and the USMCA affect its 10 member states and provinces, amid a 2026 USMCA review that moved to annual cadence and new tariffs of up to 50% on steel, aluminum, dairy, alcohol, autos, and (via Canadian counter-tariffs) pulp and paper
- Built an interactive dashboard where a user picks a sector or business and a jurisdiction on a map to see trade volume, jobs, GDP, tariff costs, and an "if USMCA ends" scenario projection
- Built a fact-sheet generation system producing 360 two-page sheets (10 jurisdictions × 36 scopes: 7 sectors, 28 businesses and all goods), each exportable as a PDF with PNG chart exports, styled to match PNWER's existing "Member Spotlight" format, with a script that checks every sheet prints as exactly 2 pages
- Built a Python (pandas) data pipeline pulling official public data only (U.S. Census Bureau, Statistics Canada, BLS, BEA, Bank of Canada, Federal Register, and later EIA, Canada Energy Regulator, BTS border-crossing data, Federal Reserve exchange rates and the Canada Gazette surtax orders), since PNWER has no internal data to draw on
- Built a daily GitHub Actions automation layer that refreshes trade news, opens a GitHub issue for each new U.S. tariff action on Canada, rebuilds trade data when new monthly figures publish, and triggers automatic redeployment (57 automated refresh commits from October 11 to December 23, 2026)
- Added data-integrity checks that block publishing if totals don't reconcile or Washington's figures don't match the Embassy of Canada's published numbers (within 3%), growing to 8 publish gates in the main build plus 16, 5 and 4 checks in the Washington/Idaho, corridor and counter-tariff pipelines
- Added Washington and Idaho trade, border, energy and investment data: Census trade by NAICS industry, BTS crossings at all 15 Washington and Idaho ports, Canadians returning through the 15 B.C. crossings facing them, EIA and Canada Energy Regulator gas, crude and electricity links, jobs in 6 border counties, and Canadian-owned company employment
- Built a cross-border corridors view covering all 25 PNWER province/territory × state pairs across 21 HS product sections since 1990, with a Grubel-Lloyd supply-chain integration score, built on a teammate's Statistics Canada cleaning notebook and reproducing its 77,616 values exactly, plus 2-page corridor fact sheets for the 14 corridors with at least US$250M of trade a year
- Built an indicative tariff-impact tracker (a difference-in-differences of the product sections a tariff hit against the corridor's other trade, with a pre-trend check); for example, B.C. to Washington wood ran about 28% below the corridor's other trade after the Section 232 lumber tariff
- Built unusual-movement alerts (beyond 2.5 standard deviations of a series' own history and at least C$5M) that open a monthly trade-alert GitHub issue, backtested since 2019 at a median of 4 flags a month; when the first alert flagged Saskatchewan to Oregon chemicals down 90%, traced it to potash switching routes (Saskatchewan's potash exports to all countries fell only 2%) and added product-level context to every alert
- Costed Canada's counter-tariffs for each PNWER member from the 3 surtax orders in force (335, 294 and 19 tariff items), matched to Canada's own import records by 8-digit tariff item and checked against the government's announced values (steel and aluminum C$15.6B vs. C$15.6B announced)
- Reconciled a teammate's B.C./Alberta data page with the dashboard (the same customs records agreed within 0.04%) and added a 0.5% publish gate between the two
- Applied two rounds of client feedback: industry partners' clarity feedback (all figures in US$, one "Not available" label, a "Risk level" key, update dates, a glossary page), which also surfaced and fixed unpublished Canadian job figures showing as zero (B.C., Alberta and Saskatchewan auto sheets showed 0 jobs; NWT minerals jobs went from 335 to about 1,850), and PNWER's December fact-sheet feedback (PNWER logo, border wording, placeholder quotes switched off)
- Verified all 21 tariff-timeline events against their official sources (Federal Register, Canada Gazette, Supreme Court, Finance Canada) in December 2026, correcting the IEEPA collection end date, lumber AD/CVD dates and Section 338 coverage
- Diagnosed and fixed four failed automation runs (two Statistics Canada source outages, a missing BLS import price index after the October 2025 federal shutdown, and a provincial-data job broken by a shared-module dependency), and redesigned the site's visual identity from green to PNWER's navy/royal blue/sky blue palette at the client's request
- Added a pull-request check that runs all 70 automated tests (47 Python pipeline tests, 23 site data tests), lint and the build, with documented rollback steps
- Moved hosting from Vercel to Cloudflare Pages when the repo transferred to PNWER's GitHub organization (Vercel's free plan is personal-use only, some government networks block vercel.app, and Vercel deployed only the account owner's commits), and set up PNWER's own address, trade.pnwer.org, which pnwer.org now embeds
- Wrote the team's technical documentation, including a decision log of 36 architecture, data-method and design decisions, a team guide and a setup guide
- Conducted Washington and Idaho research across all industries (trade, tariffs, industry landscape, politics, and PNWER's existing ties), delivered as a 7-page summary and 11-page full report with 14 follow-up questions for the client
- Presented the policy question and project timeline (slides 3-4) at the team's October 29 midterm review

**Key Metrics:** Live at trade.pnwer.org, embedded on pnwer.org | 360 auto-generated two-page fact sheets (10 jurisdictions × 36 scopes) plus 14 corridor fact sheets, each PDF-ready with PNG chart export | Public data from 9 official statistical sources (Census, StatCan, BLS, BEA, Bank of Canada, EIA, Canada Energy Regulator, BTS, Federal Reserve) plus the Federal Register and Canada Gazette | 25 province/territory × state corridors × 21 HS sections since 1990 | 8 publish gates plus 25 pipeline checks | 70 automated tests run on every pull request | 57 automated daily refreshes (Oct 11 to Dec 23, 2026) | 36-decision architecture/tradeoff log | 4 automation failures diagnosed and fixed | 21 of 22 hand-written commits | 10 jurisdictions (4 tagged in-depth: WA, ID, BC, AB) covering a $2.2T regional economy

---

### PROJECT 27: Deskscope - Real-Time Desk Vision with Classical vs. Learned Recognition and Depth-Aware AR
**Timeline:** September 2026 - December 2026 (grew out of computer vision coursework at Northeastern University)
**GitHub:** https://github.com/vatsalp2008/Deskscope
**Technologies:** C++17, OpenCV, ONNX Runtime, Core ML, PyTorch (torchvision ResNet18), Python (uv), CMake, GoogleTest, GitHub Actions, Depth Anything V2

**Description:**
- Built a real-time desk vision system in C++17 that finds every object on a desk, names it three ways (hand-built shape features, a pretrained ResNet18 embedding, and a ResNet18 CNN fine-tuned on 65 photos), learns a new object from a single view, and flags objects it has never seen, to measure how far classical vision gets and where learned models earn their cost
- Wrote the classical stages on raw pixels (blur, saturation darkening, per-frame ISODATA thresholding, morphology, two-pass union-find region labelling, central moments, oriented boxes and Hu-moment invariant features), each tested against OpenCV's own implementation
- Put three recognisers behind one interface, each with its own rule for unknown objects (scaled-Euclidean nearest-neighbour radius, cosine distance to the nearest stored view, softmax confidence); the shape and embedding recognisers learn new objects at run time from a key press, or automatically when an unknown object is held still
- Trained the CNN in PyTorch (augmentation, fixed seeds, Apple GPU via MPS) and exported both networks to ONNX, run from C++ through ONNX Runtime on the CPU or Core ML, with the C++ preprocessing verified against PyTorch's output on a test fixture
- Scored all three recognisers on the same segmented regions (937 frames of 10 learned objects, 182 frames of 3 never-learned objects): shape features reached 95.4% accuracy at 0.007 ms per object, against 96.7% for the embedding (11.8 ms CPU, 7.0 ms Core ML) and 97.5% for the fine-tuned CNN (16.8 ms, 5.9 ms); only the embedding rejected 100% of never-learned frames, while the CNN rejected 56% and called a toy car a watch in 64 of 71 frames
- Built "find similar" retrieval over 11 colour and texture features plus the embedding: the embedding reached 97.5% precision at 1, against 90.5% for the best colour feature (rg chromaticity histogram), 79.0% for the best texture feature (Laws texture energy) and 10% chance
- Built augmented reality on three targets after calibrating an iPhone camera from 38 checkerboard views (0.218 px RMS reprojection error): a checkerboard (found in 94.3% of 662 frames), The Starry Night via SIFT matching, a RANSAC homography and IPPE pose with Lucas-Kanade optical-flow tracking (100% of 1,412 frames, 0.283 px, 2.2 ms per tracked frame), and ArUco markers (99.6% of 985 frames), drawing an animated, flat-shaded 3D scene with cast shadows using no 3D library
- Added depth-aware occlusion from monocular depth (Depth Anything V2 Small, 145 ms on the CPU, 37 ms on Core ML): a robust plane fit (least median of squares, then Tukey biweight reweighting), the network's scale recovered from the pose, and a test against the virtual scene's own depth, so a passing hand hides the scene only during the pass, with nothing hidden in 131 unobstructed frames
- Built a temporal depth stabiliser that cuts frame-to-frame depth flicker by 70% (2.47 to 0.74 grey levels) on the stillest frames at 0.37 ms per frame, and reported its lag cost (it keeps 59% of the change on a moving stretch)
- Added style effects (sepia, a cartoon effect after Winnemöller et al. 2006, quantisation, colour pop, depth fog, depth edges) that never change what an object is called, and 8 command-line tools (crops, db, eval, search, bench, render, calibrate, ar) that reproduce every number in the README
- Covered it with 238 GoogleTest tests (each hand-written stage against OpenCV, geometry through a synthetic camera, C++ preprocessing against PyTorch), CI on Ubuntu without ONNX Runtime and on macOS with it, warnings treated as errors in CI, and 4 architecture decision records

**Note:** All results come from one desk in one session (65 training photos, 5 to 8 per object), timed on an Apple M3 Pro; the data set isn't published, and the README states these limits.

**Key Metrics:** 238 GoogleTest tests | 3 recognisers compared on the same regions (937 learned + 182 never-learned frames) | Shape features 95.4% vs. embedding 96.7% vs. fine-tuned CNN 97.5% accuracy | Shape features over 1,000x faster than either network on the CPU (0.007 ms vs. 11.8 / 16.8 ms per object) | Embedding rejected 100% of never-learned frames vs. 56% for the CNN | 17 ms to segment a 640×480 frame | Depth Anything V2 Small 145 ms CPU vs. 37 ms Core ML | 70% less depth flicker from the stabiliser | AR: 0.218 px calibration error; targets found in 94.3% / 100% / 99.6% of frames | 8 CLI tools | 4 ADRs

---

## PROFESSIONAL EXPERIENCE

### Head Coordinator, Community Space Manager & Audio Manager
**Organization:** BAPS Charities | **Location:** Mumbai, India / Seattle, WA | **Timeline:** Ongoing (long-term, multi-year)

- Coordinated 20+ annual programs serving 50+ participants, managing end-to-end event logistics (venue setup, supply restocking, day-of execution) across diverse age groups
- Grew program attendance by 30% over 2 years by identifying operational gaps through participant feedback and improving scheduling, communication, resource allocation
- Expanded community reach by 40% by leading peer-to-peer outreach campaigns and coordinating volunteer teams
- Serves as Audio Manager, running sound/AV equipment for weekly gatherings

---

### Operations Assistant
**Organization:** Northeastern University, Seattle Campus | **Timeline:** May 2026 - Present

- Coordinate logistics for 10+ on-campus events (space setup, venue resets, supply restocking) for student/faculty/prospective-visitor programming
- Deliver campus tours for prospective students and families as a direct point of contact
- Staff the front desk for Northeastern University's Seattle campus, the first point of contact for students, faculty and visitors
- Provide operational support across Seattle Campus Operations, including front desk and AV/video conferencing equipment
- Support major university ceremonies including commencement events
- Collaborate with admissions and student services teams

---

### Student Proctor
**Organization:** Northeastern University, College of Professional Studies | **Timeline:** April 2026 - June 2026 (3 months, on-site)

- Proctored 10 cross-campus graduate-level lectures (1 session/week), coordinating between remote and in-person participants across locations
- Supported faculty in maintaining an organized, engaging hybrid learning environment, adapting in real time to technical/logistical issues

---

### Graduate Teaching Assistant - CS 5008 (Data Structures & Algorithms in C)
**Organization:** Khoury College of Computer Sciences, Northeastern University | **Timeline:** January 2026 - May 2026 | **Instructor:** Prof. Tony Mullen

**Note:** Always title this role "Graduate Teaching Assistant" in resumes, not just "Teaching Assistant."

- Conducted weekly office hours and lab sessions for 100+ students in data structures, algorithms, C programming
- Graded 10+ homework and 9+ lab assignments (19+ total) with consistent rubrics
- Debugged complex C implementations (linked lists, trees, graphs, hash tables) with students
- Collaborated with the course instructor to refine assignments and improve learning outcomes

---

### Machine Learning Intern
**Organization:** Kalini Industries | **Timeline:** December 2024 - March 2025

- Predictive classification (TensorFlow, Scikit-learn, 85% accuracy, 5+ algorithms)
- Data pipeline (Pandas, SQL, 20+ features, 15% F1-score improvement)
- Model optimization (40% inference speedup, Flask APIs, production deployment)
- External clients (worked with external clients and customers, talking with them about the products we delivered)

---

### Software Development Intern
**Organization:** Kalini Industries | **Timeline:** January 2024 - April 2024

- Full-stack dashboard (React.js, Flask REST API, 5 production lines, sub-second latency)
- Automation tools (Python, Bash, 8 workflows, 3.2 hours daily savings, Slack API integration)
- Predictive maintenance (Random Forest, Logistic Regression, 85% accuracy, 20% downtime reduction, $50K quarterly savings)
- External clients (worked with external clients and customers, talking with them about the products we delivered)

---

## SUMMARY STATISTICS

### Overview
- **Total Projects:** 27 (25 personal/team projects + 2 open-source contributions, both merged)
- **Total Professional Experience:** 6 positions (BAPS Charities + Operations Assistant + Student Proctor + Graduate TA + 2 Kalini internships)
- **Programming Languages:** 15 total — Python, Java, TypeScript, JavaScript, Swift, Kotlin, C++, Rust (2 uses: Seattle Transit + spiceai), C, Go (E-commerce Notification service), Ruby (chef/chef contribution), C# (confirmed, no project tie yet), PowerShell (confirmed, no project tie yet), R, SQL, Shell/Bash

### Chronological Timeline

**2024:** Jan-Apr SDE Intern (Kalini) | Jun-Aug E-commerce Platform + Recommendation | Sep-Dec Housing Price | Dec 2024-Mar 2025 ML Intern (Kalini)

**2025:** Jan-May Investment Prediction | Jun-Oct F1 Analytics | Sep-Oct Seattle Transit | Sep-Nov Chess AI | Nov-Dec AI Agent Discovery | Dec 2025-Jan 2026 StreamLine + NutriTrack

**2026:** Jan-May Graduate TA | Mar-Apr MoodMeals + Traffic Accident | Apr-Jun Student Proctor | Apr-May theManager + SWARM | Apr-Present FORUM | May-Present Operations Assistant | Jun-Jul Wardrobe + PulseTrader + ScenarioForge + PerceptNet + TransitLens + EchoCoach | Jul-Aug ExperimentIQ | Jul-Present Open Source (spiceai/spiceai, 3 PRs merged: Aug and Dec) | Aug Open Source (chef/chef, merged) + EchoCoach fine-tuning/serving work | Sep-Oct Afterglow | Sep-Dec PNWER Trade & Tariffs (Experience Expo, complete) | Sep-Dec Deskscope

**Ongoing (multi-year, no fixed start date):** Head Coordinator, BAPS Charities

---

## GITHUB LINKS QUICK REFERENCE

1. StreamLine → https://github.com/vatsalp2008/StreamLine-Distributed-Messaging-Engine
2. E-commerce Platform → https://github.com/vatsalp2008/E-commerce-Platform
3. Intelligent Chess AI → https://github.com/vatsalp2008/Intelligent-Chess-AI
4. AI Agent Discovery → https://github.com/vatsalp2008/AI-Agent-Discovery
5. F1 Analytics Dashboard → https://github.com/vatsalp2008/f1-analytics-dashboard
6. Investment Prediction → https://github.com/vatsalp2008/Investment-Prediction
7. E-commerce Recommendation → https://github.com/vatsalp2008/E-commerce-recommendation-system
8. NutriTrack → https://github.com/vatsalp2008/Food-Tracker
9. Seattle Transit → https://github.com/vatsalp2008/seattle-transit-pathfinder
10. Housing Price → https://github.com/vatsalp2008/Housing-Price-Prediction
11. MoodMeals → https://github.com/vatsalp2008/MoodMeals
12. Traffic Accident Severity → https://github.com/vatsalp2008/Accidents-Severity
13. theManager → https://github.com/aditya-pandita/theManager
14. FORUM → https://github.com/vatsalp2008/Forum
15. SWARM → https://github.com/vatsalp2008/Swarm
16. Wardrobe → https://github.com/vatsalp2008/Wardrobe
17. PulseTrader → https://github.com/vatsalp2008/PulseTrader
18. ScenarioForge → https://github.com/vatsalp2008/ScenarioForge
19. PerceptNet → https://github.com/vatsalp2008/PerceptNet
20. TransitLens → https://github.com/vatsalp2008/TransitLens
21. ExperimentIQ → https://github.com/vatsalp2008/ExperimentIQ
22. Open Source: spiceai/spiceai → https://github.com/spiceai/spiceai (merged: PRs #13507, #13508, #13510)
23. Open Source: chef/chef → https://github.com/chef/chef (fork: https://github.com/vatsalp2008/chef, PR #16260, merged)
24. EchoCoach → https://github.com/vatsalp2008/EchoCoach
25. Afterglow → https://github.com/vatsalp2008/Afterglow
26. PNWER Trade & Tariffs → https://github.com/PacificNWEconomicRegion/PNWER_Trade-Tariffs (live: https://trade.pnwer.org; personal fork: https://github.com/vatsalp2008/PNWER-Trade-Tariff-Explorer)
27. Deskscope → https://github.com/vatsalp2008/Deskscope

---

## SKILLS & TECHNOLOGIES

### Programming Languages
Python, Java, TypeScript, JavaScript, Swift, Kotlin, C++, C, Rust, Go, Ruby, **C# (new)**, **PowerShell (new)**, R, SQL, Shell/Bash (15 languages)

**Note:** C# and PowerShell are confirmed genuine hands-on skills, not yet tied to a specific master-list project entry. Rust now appears in two places (Seattle Transit + spiceai contribution). Go appears via E-commerce Platform's Notification service. Ruby appears via the chef/chef open-source contribution.

### Frontend Development
React, Next.js, Angular (confirmed real for at least one application — verify current status before reuse), Vue.js (confirmed real for the PathAI application), Django (confirmed real for the PathAI application), GitLab CI (confirmed real for the PathAI application), Vite, Zustand, Three.js, **HTML (new)**, Tailwind CSS, D3.js, Recharts, Material-UI, shadcn/ui, SwiftUI

### Mobile Development (iOS)
Swift 5.9, SwiftUI, UIKit (interactive animations/gesture-driven transitions), Vision Framework, Core ML, Core Data, AVFoundation, Combine, WeatherKit, CryptoKit, PhotosUI, UserNotifications, WebSocket, gRPC

### Backend Development
Spring Boot, Flask, FastAPI, Express, Node.js, REST APIs, GraphQL, WebSocket, gRPC, **JSON (new)**

### Machine Learning & AI
- **Frameworks:** TensorFlow, PyTorch, Scikit-learn, XGBoost, LightGBM, Statsmodels
- **Techniques:** LSTM/GRU, Random Forest, Gradient Boosting, SMOTE, SHAP
- **Causal Inference/Experimentation:** CUPED, Sequential Testing, DoWhy, EconML, DiD, PSM, MLflow
- **LLM Integration:** Claude API, Gemini API, Ollama, LangChain, RAG
- **Agentic AI:** Multi-agent systems, LangGraph, prompt engineering
- **Computer Vision/GPU:** CUDA-accelerated inference (PerceptNet), TensorRT, ONNX
- **Voice AI:** OpenAI Whisper (speech-to-text), ElevenLabs (text-to-speech), Cognee (graph-vector memory)
- **Model Optimization:** LoRA fine-tuning, quantization (fp16/INT8/INT4), LLM-as-judge evaluation harnesses, statistical significance testing (t-tests)
- **Classical Computer Vision/AR (Deskscope):** OpenCV, ONNX Runtime, Core ML, Depth Anything V2, camera calibration, SIFT/ArUco pose estimation, optical flow
- **Real-Time Computer Vision/Graphics:** MediaPipe Tasks Vision (HandLandmarker), signal filtering (One Euro, Kalman, EMA), gesture state machines, Three.js (WebGL2), onnxruntime-web, Yjs CRDTs for real-time collaboration

### Databases & Data Warehousing
PostgreSQL, MongoDB, MySQL, Supabase, Redis, DuckDB, Snowflake, BigQuery, SQLite, Drizzle ORM, dbt, Cosmos DB, DynamoDB, **SQL Server (new)**, **Databricks (new)**

**Database framing:** Projects built with PostgreSQL (e.g., E-Commerce Platform, ExperimentIQ, Seattle Transit, Housing Price Prediction) have also genuinely been implemented with MySQL, and projects built with DynamoDB (e.g., Investment Prediction Platform's NoSQL layer) have also genuinely been implemented with MongoDB. When tailoring a resume, match the database framing to whichever specific SQL or NoSQL product the job description names.

### Distributed Systems
Microservices, Kafka, Event-Driven Architecture, Saga Pattern, Docker, Kubernetes

### Cloud & DevOps
AWS, Google Cloud (including BigQuery), Azure (Cosmos DB), Vercel, Cloudflare Pages, Fly.io, Docker, Kubernetes, Terraform, CI/CD, GitHub Actions, **Jenkins (new)**

### Data Science & Visualization
Pandas, NumPy, Apache Spark, Matplotlib, Seaborn, Folium, Arcade, Tableau, Power BI, **Excel (new)**, D3.js (geographic/choropleth mapping), Recharts

**Note:** HTML and Excel are confirmed genuine hands-on skills (Vatsal, 2026-12-03), not yet tied to a specific master-list project entry, like C# and PowerShell.

### Public Data & Policy Analytics
U.S. Census Bureau, Statistics Canada, BLS, BEA, Bank of Canada, Federal Register — public-data-only pipelines for trade/tariff/economic policy analysis (PNWER)

### Payment & Business Integrations
Stripe API (SWARM), QuickBooks API (theManager)

### Tools & Platforms
Git, GitHub, VS Code, Jupyter, Postman, Figma, Tauri, Playwright, Browserbase, CMake, GoogleTest, **Jira (new)**, **GitHub Copilot (new)**, **ChatGPT (new)**, **Integration testing (new)**

### Productivity & Office
**Microsoft Office (new)**, **Word (new)**, **PowerPoint (new)**, **Outlook (new)**, Excel

**Note:** SQL Server, Databricks, Jenkins, JSON, Jira, GitHub Copilot, ChatGPT, integration testing and Microsoft Office (Word, PowerPoint, Outlook, Excel) are confirmed genuine hands-on skills (Vatsal, 2026-12-23), not yet tied to a specific master-list project entry, like C#, PowerShell, HTML and Excel.

### Open Source
Merged contributions to spiceai/spiceai (Rust, Apache DataFusion query engine): PRs #13507, #13508 and #13510 merged to trunk, plus a bug report that drove the CEO's own 2,244-line correctness overhaul
Merged contribution to chef/chef (Ruby, Chef Infra Client) — PR #16260 merged to main, 2026-08-31

---

## CAREER POSITIONING

### Big Tech
Google, Meta, Amazon, Microsoft, Apple — Full-stack + ML + distributed systems + scale + native iOS

### Autonomous Vehicle Companies
Waymo, Cruise, Aurora, Motional, Mobileye, Tesla, Lucid — PerceptNet (now with CUDA) + ScenarioForge

### Financial Technology
Bloomberg, Citadel, Two Sigma, Jane Street, Robinhood, Stripe, Coinbase — PulseTrader (now with BigQuery)

### Data & Experimentation Platforms
Airbnb, Uber, Netflix, Stripe, Meta, Booking.com, Spotify — ExperimentIQ

### AI Companies
Anthropic, OpenAI, Cohere, LangChain, Perplexity — 6 agentic AI projects, plus EchoCoach's voice AI and eval/fine-tuning work

### Distributed Data Systems / Infra
Databricks, Snowflake, ClickHouse, Spice.ai, database/query-engine companies — merged open-source contribution fixing real correctness bugs in a Rust/DataFusion query engine, plus a bug report that drove the CEO's own overhaul

### Infrastructure & Configuration Management
Chef/Progress Software, HashiCorp, Puppet, Ansible, Red Hat — merged open-source contribution to Chef Infra Client fixing a bug affecting every Chef resource, with a contested code review won on the strength of in-repo precedent research

### Mobile-First Companies
Instagram, Snap, TikTok, Pinterest, Uber, DoorDash, Lyft — iOS (now with UIKit) + Android

### Accessibility & Social Impact
Google Accessibility, Microsoft Accessibility, Be My Eyes, Aira, Hopelink — TransitLens

### Civic Tech & Nonprofits
Code for America, Civic Hall, Knight Foundation, Urban Institute — FORUM, TransitLens, Traffic Accident, PNWER Trade & Tariffs (public-private trade policy nonprofit)

### Economic Policy & Trade Analytics
PNWER, think tanks, government economic offices, trade associations — PNWER Trade & Tariffs: a public-data-only trade/tariff dashboard and auto-generated fact-sheet system built for a 10-jurisdiction cross-border economic region

### Robotics & Simulation
Boston Dynamics, Applied Intuition, Foretellix, NVIDIA Isaac Sim, Cognata — ScenarioForge + PerceptNet (CUDA)

### Creative Tools & Real-Time Graphics
Figma, Adobe, Unity, NVIDIA (graphics/creative tooling), WebGL/real-time rendering companies — Afterglow (MediaPipe hand tracking, Three.js/WebGL2 rendering, real-time multiplayer via Yjs CRDTs, on-device ONNX inference)

### Startups
YC Companies, Series A-C — SWARM (now with real Stripe billing integration)

### Research Institutions
PhD Programs, Think Tanks, Academic Labs — FORUM, EchoCoach's rigorous eval methodology

### Government & Civic Tech
USDS, 18F, Municipal Innovation — FORUM + Traffic Accident + PNWER Trade & Tariffs

### Founding Your Own Company
VC-Backable, Bootstrapped, Grant-Funded — SWARM (real Stripe integration), phased roadmap

---

## PORTFOLIO HIGHLIGHTS

### Technical Mastery
✅ 15 languages (incl. confirmed C#, PowerShell) ✅ Full-stack ✅ ML/DL (5 projects) ✅ AI/LLM (7 agentic/voice projects) ✅ Distributed systems (incl. Kubernetes) ✅ Security/compliance ✅ Causal inference (CUPED, DiD, PSM) ✅ Systems-level correctness rigor (2 merged OSS contributions fixing real bugs, in Rust and Ruby codebases) ✅ Business/payment integrations (Stripe, QuickBooks) ✅ Model optimization (LoRA fine-tuning, quantization, rigorous evaluation harnesses) ✅ Real-time computer vision & graphics engineering (hand tracking, signal filtering, WebGL rendering, CRDT-based multiplayer) ✅ Public-data pipeline engineering with build-time data validation and automated multi-source reconciliation (PNWER)

### Domain Breadth
✅ E-commerce ✅ Sports analytics (Power BI) ✅ FinTech (PulseTrader, BigQuery) ✅ Autonomous Vehicles ✅ Healthcare/wellness ✅ Fashion/Style ✅ Public safety (Tableau) ✅ Accessibility ✅ Civic tech ✅ Developer tools ✅ Legal/compliance ✅ Experimentation/data infra ✅ Open-source distributed data systems (spiceai/spiceai, merged) ✅ Open-source infrastructure/config management (chef/chef, merged) ✅ Voice AI / interview coaching (EchoCoach) ✅ Creative tools / real-time computer vision (Afterglow) ✅ Trade & economic policy analytics (PNWER)

### Standout Qualities
✅ Research capability ✅ Entrepreneurial execution ✅ Production mindset ✅ Ethical awareness ✅ Open source commitment (4 merged PRs across 2 projects: 3 in spiceai/spiceai, 1 in chef/chef) ✅ Scale handling (7.7M records, 10M+ simulated events) ✅ Community leadership (BAPS Charities: 20+ programs, 50+ participants, 30% attendance growth, 40% reach expansion) ✅ Rigorous, honest measurement (EchoCoach's eval harness surfaced a real tradeoff rather than a clean win) ✅ Systems engineering discipline under a phase-gated process (Afterglow: pure deterministic core, replay-based testing, documented ADRs, CI-enforced performance budgets) ✅ Real-world client delivery (PNWER: direct nonprofit client, 6-person team, live production site with daily automation and documented decision-making)

---

**Last Updated:** November 2026
**Document Version:** v23.0 (supersedes v21.0 and the v22.0 update layer)
**Total Projects:** 27 | **Total Professional Experience:** 6
**Contact:** https://github.com/vatsalp2008
**Portfolio:** https://vatsalp2008.github.io/Portfolio/
