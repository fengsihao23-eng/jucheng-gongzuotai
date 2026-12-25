FROM mcr.microsoft.com/playwright:v1.62.1-noble
WORKDIR /collector
RUN npm install --no-audit --no-fund --omit=dev --ignore-scripts --save-exact playwright@1.62.1
COPY collector.mjs ./
USER pwuser
ENTRYPOINT ["node", "/collector/collector.mjs", "/state"]
