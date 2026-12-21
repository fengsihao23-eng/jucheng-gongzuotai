#!/bin/sh
# 无挂载的临时容器。只从标准输入读取一个文件，标准输出仅写 PDF。
set -eu
umask 077
case "$1" in
  doc|docx) filter=writer_pdf_Export ;;
  ppt|pptx) filter=impress_pdf_Export ;;
  *) exit 2 ;;
esac
mkdir -p /tmp/profile/user
cat >/tmp/profile/user/registrymodifications.xcu <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
</oor:items>
EOF
cat >"/tmp/input.$1"
options='{"ExportHiddenSlides":{"type":"boolean","value":"true"},"UseLosslessCompression":{"type":"boolean","value":"true"},"ReduceImageResolution":{"type":"boolean","value":"false"},"ExportNotesPages":{"type":"boolean","value":"false"},"IsSkipEmptyPages":{"type":"boolean","value":"false"}}'
soffice -env:UserInstallation=file:///tmp/profile --headless --nologo --norestore --nodefault --nofirststartwizard \
  --convert-to "pdf:$filter:$options" --outdir /tmp "/tmp/input.$1" >&2
test -s /tmp/input.pdf
cat /tmp/input.pdf
