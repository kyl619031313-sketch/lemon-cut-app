#import <Vision/Vision.h>
#import <CoreImage/CoreImage.h>
int maskFrame(unsigned char *rgb, int width, int height, unsigned char *out) {
 @autoreleasepool {
    static VNGeneratePersonSegmentationRequest *request;
    static CIContext *context;
    if (!request) {
        request = [VNGeneratePersonSegmentationRequest new];
        request.qualityLevel = VNGeneratePersonSegmentationRequestQualityLevelBalanced;
        request.outputPixelFormat = kCVPixelFormatType_OneComponent8;
        context = [CIContext contextWithOptions:nil];
    }
    NSData *data = [NSData dataWithBytes:rgb length:width*height*4];
    CIImage *image = [CIImage imageWithBitmapData:data bytesPerRow:width*4 size:CGSizeMake(width,height)
                                            format:kCIFormatRGBA8 colorSpace:nil];
    VNImageRequestHandler *handler = [[VNImageRequestHandler alloc] initWithCIImage:image options:@{}];
    NSError *error = nil;
    if (![handler performRequests:@[request] error:&error] || !request.results.count) return -1;
    CIImage *mask = [CIImage imageWithCVPixelBuffer:request.results.firstObject.pixelBuffer];
    mask = [mask imageByApplyingTransform:CGAffineTransformMakeScale(width/mask.extent.size.width,height/mask.extent.size.height)];
    [context render:mask toBitmap:out rowBytes:width bounds:CGRectMake(0,0,width,height) format:kCIFormatL8 colorSpace:nil];
    return 0;
 }
}

int simplifiedText(const char *source, char *target, size_t size) {
    @autoreleasepool {
        NSMutableString *s = [[NSString stringWithUTF8String:source] mutableCopy];
        if (!s || !CFStringTransform((__bridge CFMutableStringRef)s, NULL, CFSTR("Traditional-Simplified"), false)) return 0;
        return [s getCString:target maxLength:size encoding:NSUTF8StringEncoding];
    }
}
