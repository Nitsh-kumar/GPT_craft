FROM docker.io/library/node:24-bookworm-slim
WORKDIR /app/frontend
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund --loglevel=error
COPY . .
CMD ["npx", "vite", "--host", "0.0.0.0", "--port", "3000", "--strictPort"]
