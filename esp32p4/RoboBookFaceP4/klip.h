// klip.h : format klip animasi (dibuat oleh tools/png_ke_klip.py)
#pragma once
#include <stdint.h>
struct KlipInfo {
  const char *nama;
  uint16_t w, h, frames;
  const uint16_t *palet;     // RGB565, maksimal 16 warna
  const uint16_t *jeda;      // ms per frame
  const uint32_t *posisi;    // awal data tiap frame (frames + 1 entri)
  const uint8_t *data;       // RLE: (warna<<4)|(panjang-1), nibble 15 = varint (panjang-16)
};
