const form = document.getElementById("expense-form");
const dateInput = document.getElementById("date");
const categoryInput = document.getElementById("category");
const amountInput = document.getElementById("amount");
const saveBtn = document.getElementById("save-btn");
const message = document.getElementById("message");
const totalEl = document.getElementById("total");
const listEl = document.getElementById("expense-list");
const tableEl = document.getElementById("expense-table");
const emptyEl = document.getElementById("empty");

const won = (n) => `${n.toLocaleString("ko-KR")}원`;

function todayLocal() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function showMessage(text, kind) {
  message.textContent = text;
  message.className = `message ${kind || ""}`;
}

function render({ items, total }) {
  listEl.replaceChildren(
    ...items.map((item) => {
      const tr = document.createElement("tr");
      const cells = [item.date, item.category, won(item.amount)];
      cells.forEach((text, i) => {
        const td = document.createElement("td");
        td.textContent = text;
        if (i === 2) td.className = "num";
        tr.appendChild(td);
      });
      return tr;
    })
  );
  tableEl.hidden = items.length === 0;
  emptyEl.hidden = items.length !== 0;
  totalEl.textContent = won(total);
}

async function loadExpenses() {
  try {
    const res = await fetch("/api/expenses");
    if (!res.ok) throw new Error();
    render(await res.json());
  } catch {
    showMessage("목록을 불러오지 못했습니다. 서버가 켜져 있는지 확인하세요.", "error");
  }
}

// 화면 검증(서버도 같은 규칙으로 다시 검증한다)
function validate() {
  if (!dateInput.value) return "날짜를 입력하세요.";
  const raw = amountInput.value.trim();
  if (raw === "") return "금액을 입력하세요.";
  if (!/^\d+$/.test(raw) || Number(raw) < 1) return "금액은 1원 이상의 정수로 입력하세요.";
  return null;
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  // type=number 칸에 숫자가 아닌 값이 들어가면 value가 ""가 되므로 badInput도 확인한다.
  const error = amountInput.validity.badInput ? "금액은 1원 이상의 정수로 입력하세요." : validate();
  if (error) {
    showMessage(error, "error");
    return;
  }

  saveBtn.disabled = true;
  try {
    const res = await fetch("/api/expenses", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        date: dateInput.value,
        category: categoryInput.value,
        amount: Number(amountInput.value.trim()),
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      showMessage(data.error || "저장하지 못했습니다.", "error");
      return;
    }
    render(data);
    amountInput.value = "";
    amountInput.focus();
    showMessage("저장했습니다.", "ok");
  } catch {
    showMessage("저장하지 못했습니다. 서버가 켜져 있는지 확인하세요.", "error");
  } finally {
    saveBtn.disabled = false;
  }
});

const adviceBtn = document.getElementById("advice-btn");
const adviceMessage = document.getElementById("advice-message");
const adviceResult = document.getElementById("advice-result");

adviceBtn.addEventListener("click", async () => {
  adviceBtn.disabled = true;
  adviceResult.hidden = true;
  adviceMessage.textContent = "분석 중입니다… (AI 응답은 최대 1분 걸릴 수 있습니다)";
  adviceMessage.className = "message";
  try {
    const res = await fetch("/api/advice", { method: "POST" });
    const data = await res.json();
    if (!res.ok) {
      adviceMessage.textContent = data.error || "분석하지 못했습니다.";
      adviceMessage.className = "message error";
      return;
    }
    const label = document.getElementById("advice-label");
    const isReal = data.source === "openrouter";
    label.textContent = isReal ? `AI 응답 · 모델 ${data.model}` : data.label;
    label.className = isReal ? "badge real" : "badge";
    document.getElementById("advice-summary").textContent = data.summary;
    document.getElementById("advice-tip").textContent = data.advice;
    adviceMessage.textContent = "";
    adviceResult.hidden = false;
  } catch {
    adviceMessage.textContent = "분석하지 못했습니다. 서버가 켜져 있는지 확인하세요.";
    adviceMessage.className = "message error";
  } finally {
    adviceBtn.disabled = false;
  }
});

dateInput.value = todayLocal();
loadExpenses();
