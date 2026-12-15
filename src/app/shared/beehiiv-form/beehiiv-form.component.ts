import { Component, AfterViewInit, ElementRef, Renderer2 } from '@angular/core';

@Component({
  selector: 'app-beehiiv-form',
  template: `<div class="beehiiv-embed"></div>`,
  styles: [`
    .beehiiv-embed { margin: 0 auto; max-width: 420px; }
  `]
})
export class BeehiivFormComponent implements AfterViewInit {
  constructor(private renderer: Renderer2, private el: ElementRef) {}

  ngAfterViewInit() {
    const wrapper = this.el.nativeElement.querySelector('.beehiiv-embed');
    const script = this.renderer.createElement('script');
    this.renderer.setAttribute(script, 'src', 'https://subscribe-forms.beehiiv.com/v3/loader.js');
    this.renderer.setAttribute(script, 'data-beehiiv-form', '33c651a5-2204-4cfb-a0f3-44196aae0957');
    this.renderer.setAttribute(script, 'async', '');
    this.renderer.appendChild(wrapper, script);
  }
}
