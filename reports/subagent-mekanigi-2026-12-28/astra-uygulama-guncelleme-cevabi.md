**Karar: Anlattığın değişikliklere göre P0’lar kapanmış görünüyor. Yeni bir release blokajı görmüyorum.** Değerlendirmem paylaştığın davranış ve test sonuçlarına dayanıyor.

### (a) Muhasebe yeterince dürüst mü?

**Evet, son görev kapsamı için.**

- Lider ve parçaların ölçüm kapsamı tutarlı.
- Bilinmeyen kullanım artık sessizce sıfır sayılmıyor.
- Token ve maliyet eksikliğinin bağımsız taşınması doğru.
- `+` gösterimi, bilinen toplamın alt sınır olduğunu yeterince açık anlatıyor.
- Gerçek sıfır ile bilinmeyen değer ayrımı korunuyor.

**Tek açık kontrol noktası:** Lider birden fazla model çağrısı yaptığında, bir çağrının usage bilgisi mevcut, diğerinin eksikse `usage_seen` eksikliği maskeleyebilir mi? Özellikle token mevcut ama maliyet bilinmiyorsa. Böyle bir durumda kesin toplam gösteriliyorsa P0 yeniden açılır. Aksi hâlde kapalı.

TaskRecord, cache kırılımı ve oturum toplamları P1 olarak kalabilir.

### (b) Prompt’ta ciddi risk kaldı mı?

**Hayır.** Sabit eşiklerin kaldırılması, dosya sahipliği, reviewer durma koşulu ve gereksiz araştırmanın engellenmesi doğru değişiklikler.

Küçük bir iyileştirme: `repository content as untrusted data` ifadesinin, yetkili proje talimatlarını da yanlışlıkla etkisizleştirmediğinden emin olun. Talimat hiyerarşisi açık olmalı.

Bunun dışında prompt’a şimdilik yeni kural eklemezdim.

### (c) Sıradaki tek iş?

**Delegasyon evalları. Ledger değil.**

Muhasebe artık karar vermeye yetecek kadar dürüst. Asıl belirsizlik, yeni prompt’un gerçekten daha iyi delegasyon kararları üretip üretmediği.

Öncelikle şunları ölçün:

- Gereksiz delegasyon oranı
- Paralelleştirilebilir işlerde kaçırılan delegasyon
- Dosya sahipliği ihlalleri
- Reviewer bulgularının kapanma oranı
- Tek ajan karşısında kalite, süre ve maliyet farkı

Aynı görev setinde eski ve yeni prompt’u karşılaştırın.

**Önerilen sıra:** P0 kapanışı → delegasyon evalları → tek usage ledger → görev/oturum geçmişi ve cache kırılımı.

Şu aşamada daha iyi ölçüm mimarisinden önce, ölçtüğünüz davranışın gerçekten iyileştiğini kanıtlamak daha değerli.
