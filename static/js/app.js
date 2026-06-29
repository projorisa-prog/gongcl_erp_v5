// 공간클리닉 ERP 공통 JS

// HTMX 모달 닫기
function closeModal() {
    const modal = document.getElementById('modal-overlay');
    if (modal) modal.remove();
}

// ESC 키로 모달 닫기
document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape') closeModal();
});

// 모달 오버레이 클릭으로 닫기
document.addEventListener('click', function(e) {
    if (e.target.id === 'modal-overlay') closeModal();
});

// 전체 체크박스 토글
function toggleAllCheckboxes(source) {
    const checkboxes = document.querySelectorAll('.row-checkbox');
    checkboxes.forEach(cb => {
        cb.checked = source.checked;
    });
}

// 선택된 행 ID 수집
function getSelectedIds() {
    const checked = document.querySelectorAll('.row-checkbox:checked');
    return Array.from(checked).map(cb => cb.value);
}

// 선택 삭제
function deleteSelected(url) {
    const ids = getSelectedIds();
    if (ids.length === 0) {
        alert('삭제할 항목을 선택해주세요.');
        return;
    }
    if (!confirm(`선택된 ${ids.length}건을 삭제하시겠습니까?`)) return;

    fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ids: ids }),
    })
    .then(response => {
        if (response.ok) {
            location.reload();
        } else {
            alert('삭제에 실패했습니다.');
        }
    });
}

// 토스트 메시지
function showToast(message, type = 'success') {
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.textContent = message;
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 3000);
}

// 월별 조회 변경 시 폼 제출
function changeMonthSubmit() {
    document.getElementById('month-form').submit();
}
